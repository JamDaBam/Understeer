"""The main window.

Parts of it live in their own modules as mixins: the live input display
(live_input.py), presets (presets.py) and the preferences (preferences.py).
"""
import errno
import logging
import os
import pathlib
import stat
import time
import weakref
from collections import namedtuple
from types import MappingProxyType

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from .. import (APP_ICON, APP_ID, capabilities, config, device_info, display,
                games, releases, report)
from .. import log as session_log
from ..answers import FILE as ANSWERS_FILE, Answers
from ..device import (AUTO, CHANGE_CONFIRMED, CHANGE_ELSEWHERE, CHANGE_NOT_WRITTEN,
                      CHANGE_TIMED_OUT, CHANGE_WAITING, GAMES_GROUP, INTERFACE_OK,
                      INTERFACE_OUTDATED, MAX_SLOTS,
                      MODE_SETTLE_SECONDS, OLD_UDEV_RULE_PATH, OP_MODE,
                      OP_SLOT, OP_VALUES, REFUSED_BUSY, REFUSED_FOLDER,
                      REFUSED_GENERATION, REFUSED_NOT_PERMITTED, REFUSED_UNCHANGED,
                      REFUSED_VALUE, RIMS,
                      SLOT_READY, ModeChange, SlotChange, TuningGuard,
                      TuningMode, TuningWriteResult, advanced_auto_offered,
                      can_write, check_tuning,
                      describe_access, expect_tuning, find_device_path,
                      find_rumble_path, input_permission_hint, join_group,
                      model_id, old_udev_rule, permission_hint,
                      observable_slots, read_slot_strict, read_value_strict,
                      sample_tuning, slot_interface, slots_in_menu, steering_range,
                      tuning_identity,
                      wheel_info, write_tuning, write_values, STANDARD_SLOTS,
                      VALUE_INVALID, VALUE_MISSING, VALUE_READY,
                      VALUE_UNREADABLE)
from .. import i18n
from ..i18n import _
from ..inputs import InputMonitor
from ..settings import (ADVANCED_GROUPS, MAX_SLOT, SETTINGS, SETTINGS_BY_ID,
                        SIM_DEFAULTS, SLOTS, TABS, VIEWS, plausible)
from . import layout, toolkit_versions
from .games_page import GamesPage
from .handlers import weakly
from .live_input import LiveInputMixin
from .menus import menu_section
from .preferences import LAYOUTS, PRESET_ON_DISPLAY, PreferencesMixin
from .presets import (APPLIED_STATE, CHECKING_STATE, LIMITED_STATE, NO_EXPECTATION,
                      NO_GUARD, OTHER_BATCH, UNCONFIRMED_STATE, PresetsMixin,
                      failed_write_attempted, failed_write_note, not_taken_names,
                      refusal_text)
from .update_check import UpdateCheckMixin
from .diagnostics_page import DiagnosticsPage
from .report_dialog import ReportDialog
from .setting_tile import (CONTEXT_UNCONFIRMED, DRIVER_NOT_READY, INVALID_VALUE,
                           MISSING_UNCONFIRMED, NO_PERMISSION, NOT_PROVIDED,
                           NOT_READ_BACK, OBSERVED, READ_ERROR, UNOBSERVED,
                           SettingTile)
from .dates import date_text
from .names import label_factory, name_label, short
from .apply_offer import ApplyOfferMixin
from .trash_dialog import TrashMixin
from .library_dialog import LibraryMixin
from .preset_dialogs import PresetDialogsMixin
from .share_dialog import ShareMixin

LIVE_DELAY_MS = 120
WATCH_MS = 250       # how often to look for changes made on the wheelbase
PLUG_TICKS = 4       # ... and every 4th time (1 s) for a wheelbase plugged in or out
CAPS_TICKS = 8       # ... and every 8th time (2 s) for the hardware functions
ACCESS_LOOKS = 8     # how often (2 s) one plugged in is looked at for write access
INPUT_SETTLE_MS = 2000  # udev may give access to a new input device a bit later
GAMES_WATCH_MS = 2000   # how often to look for started games
MIN_WIDTH, MIN_HEIGHT = 440, 510    # of the window
DIALOG_MIN_WIDTH = 720  # big dialogs: About, What's New, Preferences, ...
DIALOG_MIN_HEIGHT = 680
DIALOG_MAX_WIDTH = 1000
TOAST_MIN_MS = 4000     # how long a short message stays
TOAST_MS_PER_CHAR = 60  # ... longer ones by their length
TOAST_MAX_MS = 10000    # ... at most
TOAST_BUTTON_MS = 10000  # ... with a button such as Undo, to have time to click
TOAST_CHARS = 50        # the widest a message gets, longer ones wrap
TOAST_MIN_CHARS = 30    # ... and the narrowest it is kept, for narrow windows
TOAST_LINES = 12        # longer ones end in "…"

log = logging.getLogger("understeer.window")


def toast_ms(text):
    """How long a message without a button stays: by its length."""
    return min(TOAST_MAX_MS, max(TOAST_MIN_MS, len(text) * TOAST_MS_PER_CHAR))


class Placed(namedtuple("Placed", "requested skipped shown queued left_out "
                                  "pending_before pending_after")):
    """What _place_values() did with values: facts only, no result. Every
    mapping is a copy made then, that can't be changed: changing pending
    or a control later changes nothing here.

    requested: the values asked for, {id: value}, in their order.
    skipped: the ones not shown, {id: why}: "no control" (no tile for the
        id), "not provided" (its tile can't be used: the driver doesn't
        provide it) or "not read" (its tile can't be used: its value
        couldn't be read reliably); without a wheelbase as the last one
        left them.
    shown: the others, {id: what the tile shows after row.set()}.
    queued: what _queue() put into pending, {id: value}; with a wheelbase
        only, else nothing is queued.
    left_out: ids _queue() took out of pending or left out: there is no
        write access (writable False) and the value shown is the one
        device_values holds for it, read or written before (it may be out
        of date).
    pending_before, pending_after: pending before and after, {id: value}.
    """
    __slots__ = ()

    @property
    def adjusted(self):
        """{id: value shown} where the tile shows another value than asked
        for, e.g. a steering angle in its steps or cut to the wheelbase."""
        return {a: v for a, v in self.shown.items() if v != self.requested[a]}

    @property
    def earlier(self):
        """ids pending before that these values didn't touch: still
        pending, but nothing of these values."""
        return tuple(a for a in self.pending_before
                     if a not in self.queued and a not in self.left_out)

    def change(self, attr_id):
        """What these values did to pending for attr_id: "added",
        "replaced" (another value was pending), "again" (the same value
        was pending and is put there again), "removed" (was pending, left
        out now), "left out" (wasn't pending, isn't now), or None (not
        queued, not left out)."""
        before = self.pending_before.get(attr_id)
        if attr_id in self.queued:
            if attr_id not in self.pending_before:
                return "added"
            return "again" if before == self.queued[attr_id] else "replaced"
        if attr_id in self.left_out:
            return "removed" if attr_id in self.pending_before else "left out"
        return None


# What _write_pending() wrote: facts only, every mapping a copy made then.
# paths: {id: path of its file}, in the order handed on; writes: {path:
# value} as handed on to write_tuning() under one permit; failed: the paths
# of the ids not written, in that order; failed_ids: those ids: failed,
# refused or not tried, none of them known to be written; ok: the ids the
# driver took (written), which is not that the value was read back nor any
# confirmation by the wheelbase; readback: {id: value read afterwards or
# None} for every id handed on, also ones pending before the values of a
# preset: it never makes a failed one written. Kept apart: errors ((id,
# error), the one write that failed: the batch ended there), refused ((id,
# why), not tried: the permit didn't hold, see device.REFUSED_* and
# presets.refusal_text()) and not_tried (ids after a failure or refusal).
# attempted: the ids whose write() was called (device.TuningWriteResult).
# not_taken: {id: (value written, value kept)} of those of ok the wheelbase
# ignored, as far as known by then (answers.Answers).
Written = namedtuple("Written", "paths writes failed failed_ids ok "
                                "readback errors refused not_tried attempted "
                                "not_taken",
                     defaults=((), MappingProxyType({})))


class SwitchFollow:
    """What the app knows of the slot or menu switch its TuningGuard holds
    (TuningGuard.change), beyond the guard: kept by TunerApplication next
    to the guard, never by a window, so a rebuilt window, the background
    and a wheelbase plugged in again follow the same switch, and its end
    is told and its release asked for once (TunerWindow._follow_switch()).
    In this process only.

    change: the switch the fields are for (follow()); told: its end was
    told; tried: the state read (TunerWindow._switch_state()) release()
    was last refused for, or not asked for (not valid): asked again only
    once another one is read;
    refusal: the reason last refused; settle: time.monotonic() until which
    the switch of the tuning menu stays unusable (MODE_SETTLE_SECONDS,
    nothing is read or written for it)."""
    NOT_TRIED = object()        # tried before release() was asked at all

    def __init__(self):
        self.change = None
        self.told = False
        self.tried = self.NOT_TRIED
        self.refusal = None
        self.settle = 0.0

    def follow(self, change):
        """Make the fields those of change, as new if it is another one."""
        if change is not self.change:
            self.change, self.told = change, False
            self.tried, self.refusal = self.NOT_TRIED, None


class TunerWindow(LiveInputMixin, PresetsMixin, PreferencesMixin, TrashMixin,
                  LibraryMixin, ShareMixin, PresetDialogsMixin, UpdateCheckMixin,
                  ApplyOfferMixin, Adw.ApplicationWindow):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.set_title("Understeer")
        self.set_default_size(1060, 780)
        # With breakpoints a window no longer gets a minimum size from its
        # content. Everything fits into this one, see _set_narrow().
        self.set_size_request(MIN_WIDTH, MIN_HEIGHT)
        layout = config.get_text("layout")
        self.layout = layout if layout in LAYOUTS else "full"

        self.device_path = find_device_path()
        self.rumble_path = find_rumble_path()
        self.writable = bool(self.device_path) and can_write(self.device_path)
        self._access_looks = 0      # at one plugged in, see _check_plugged()
        # The app's one guard over tuning writes (TunerApplication) and what
        # it knows of the switch the guard holds, never the window's own:
        # without both nothing is written there
        app = self.get_application()
        guard = getattr(app, "tuning_guard", None)
        follow = getattr(app, "tuning_switch", None)
        shared = isinstance(guard, TuningGuard) and isinstance(follow, SwitchFollow)
        self.tuning_guard = guard if shared else None
        self.tuning_switch = follow if shared else None
        # What the values pending are bound to (device.TuningExpectation,
        # made when the first of them was changed): only while some are
        # pending, see _bind_values()
        self._values_expected = None
        self.wheel = {}          # see device.wheel_info()
        self.capabilities = None  # see capabilities.detect()
        # device.slot_interface() of the folder of the wheelbase as last
        # looked at, None without a wheelbase (_read_interface())
        self.interface = None
        # Text Understeer last wrote to the display, None if unknown
        self._display_shown = self._display_text_sent = None
        self.tuning_mode = TuningMode()     # Standard or Advanced tuning menu
        self._mode_caps_identity = None   # identity at capability detection
        self._mode_needs_read = False      # a slot and its values to read anew
        # Steering angle of the wheelbase: largest angle, value for Auto
        self.angle_max, self.angle_auto = SETTINGS_BY_ID["SEN"]["hi"], None
        self._in_background = False     # window hidden, still watching games
        self._shut_down = False
        self._news = []                 # versions still to show after an update
        # Settings files that couldn't be saved for a change the user made
        # (see _settings_refused()): whose dialog is open, still to show
        self._settings_open = set()
        self._settings_waiting = []
        self._save_dialog = None        # asking to save the active preset

        self.rows = {}           # attr id -> SettingTile
        self.pending = {}        # attr id -> value waiting to be written
        self.device_values = {}  # attr id (and "SLOT") -> last value read or written
        # attr id -> (state, cause) of its value (setting_tile.NOT_PROVIDED,
        # UNOBSERVED, OBSERVED): changed together with device_values only,
        # by _set_value_state(); device_values holds a number for an id
        # exactly when its state is OBSERVED, else None
        self.value_states = {}
        # ids whose tile shows a stand-in for the value read (one it can't
        # show as it is): no baseline, not saved, not in sync
        self._shown_otherwise = set()
        # Hears which values the wheelbase takes
        self.answers = Answers((s["id"] for s in SETTINGS), path=ANSWERS_FILE)
        self._read_context = None   # what the last full read is bound to
        self._d1_status_context = None
        self._last_value_refusal = None
        self._toast = None       # shown message, replaced by the next one
        self._toast_timer = 0
        self._toast_action = None   # what its button does
        self._live_timer = 0
        # After an import that stopped partway (preferences.py): covers are
        # downloaded by themselves only once the user asks for covers again
        # (GamesPage.search_covers()), or after a restart
        self._covers_held = False
        # ... and the tray icon isn't known to be as set: closing the
        # window then quits, never runs on hidden without it (_on_close())
        self._tray_unsure = False

        self.model = None           # wheelbase model, e.g. "0EB7:0020"
        self.slot_names = {}        # slot number -> name chosen by the user
        self.standard_slot_names = {}   # ... in the Standard menu (0 Auto, 1 Custom)
        self.slot_count = SLOTS     # slots 1-5 of the Advanced menu
        self._slot_list = []        # slot numbers in the slot menu, 0 = Auto
        self._prefs_toast = None    # the message shown in the preferences
        self._filling_slot_names = False

        self.active_preset = None   # path of the last applied/saved preset
        self.active_values = {}     # values stored in that preset
        # What that preset is known to be (applied, pending, ...) and the
        # values its tiles showed otherwise when it was applied, see
        # presets.py (_finish_preset)
        self.preset_state = None
        self.preset_adjusted = {}   # attr id -> (value asked for, shown)
        # Which preset is active in which slot, see _follow_slot()
        self._slot_presets = {}     # (advanced, slot) -> preset path
        self._preset_slot = None    # (advanced, slot) the active preset is in
        # The active preset was never written to the wheelbase it is shown
        # with (waited for Apply, loaded without one, chosen before it got
        # connected): kept out of the slots, see _follow_slot()
        self._preset_unwritten = False
        # The preset waiting for Apply, as placed (presets._PendingPreset)
        self._pending_preset = None
        # A preset applied as confirmed in this slot, and in the slots left
        # since: (advanced, slot) -> presets._SlotConfirmed (E9-b)
        self._confirmed_here = None
        self._slot_confirmed = {}
        self._preset_check = None
        # A wheelbase got connected with a preset active: whether its values
        # are still to be looked at, and what for (_follow_reconnect())
        self._reconnect_due, self._reconnect_check = False, None
        self._preset_display_request = None
        self._preset_baselines = {}
        self._preset_write_context = None
        self._preset_write_ids = set()
        # The slot isn't known for certain (not read yet, or a write of it
        # failed and may have switched it all the same): none of those is
        # kept or told as confirmed then, see _load_from_device()
        self._slot_unsure = True
        self._preset_names = {}     # preset path -> name, see _rebuild_preset_menu

        self.inputs = InputMonitor(self._on_input, self._on_input_gone)
        # With the state axes.json was read in (config.save_axis_roles())
        (self.axis_roles, self.roles_before_hidden,
         self.axes_loaded) = config.read_axis_roles()
        self.show_hidden_axes = False
        self.axis_widgets = {}   # axis key -> (level bar, value label, max label)
        self._input_timer = 0
        # Pages of the Diagnostics view, see DiagnosticsPage
        self.diagnostics_page = None
        self.axis_diagnostics = self.button_diagnostics = None
        self.led_diagnostics = None
        self._open_groups = set()   # advanced groups the user opened
        self._group_summaries = []  # updates their one-line values
        self._closed_folders = config.closed_folders()  # on the Presets page

        self._build_actions()
        self._build_ui()
        self._refresh_device_state()
        self._start_inputs()
        self._watch = GLib.timeout_add(WATCH_MS, self._check_device)
        app = self.get_application()
        self._game_watch = getattr(app, "game_watch", None) or games.StartWatch()
        self._games_watch = GLib.timeout_add(GAMES_WATCH_MS, self._check_games)
        GLib.idle_add(lambda: self._check_games() and False)
        GLib.idle_add(lambda: self._announce_update() and False)
        GLib.idle_add(lambda: self._start_update_check() and False)
        self.connect("close-request", self._on_close)
        self.connect("notify::visible", lambda w, _p: self._show_settings_waiting())
        self._listen_for_refusals()

    # -----------------------------------------------------------------------
    # Settings files that can't be saved
    # -----------------------------------------------------------------------
    def _listen_for_refusals(self):
        """Be told by config when a settings file isn't written. Held
        weakly: a window gone or shut down hears nothing; one made later
        takes over. What the listener does can't change what was saved
        (config catches its errors too)."""
        ref = weakref.ref(self)

        def listener(path, automatic, why):
            window = ref()
            if window is None or window._shut_down:
                return
            try:
                window._settings_refused(path, automatic)
            except Exception:
                log.exception("Could not tell that %s wasn't saved", path)

        config.set_refusal_listener(listener)

    def _settings_refused(self, path, automatic):
        """config didn't write the settings file path (logged there, told
        once per file and state). Automatic writes are only logged; for a
        change the user made, a dialog: at once, or once the window is
        seen again (in the background)."""
        if not automatic:
            self._settings_dialog(pathlib.Path(path).name)

    def _settings_dialog(self, file_name):
        """Tell that file_name couldn't be saved; never twice at once. With
        the window hidden, kept until it shows."""
        if file_name in self._settings_open:
            return
        if self._in_background or not self.get_visible():
            if file_name not in self._settings_waiting:
                self._settings_waiting.append(file_name)
            return
        self._settings_open.add(file_name)
        d = Adw.AlertDialog(
            heading=_("Settings Not Saved"),
            body=_("Understeer could not save {file}: it can't be read or "
                   "written, or it was changed while Understeer was open. The "
                   "file was left as it is, and your change is not saved in "
                   "it. The log tells more.").format(file=file_name))
        d.add_response("ok", _("OK"))
        d.set_default_response("ok")
        d.set_close_response("ok")
        d.connect("closed", lambda d: self._settings_open.discard(file_name))
        d.present(self)

    def _show_settings_waiting(self):
        """The window shows: tell what couldn't be saved meanwhile."""
        if self._in_background or not self.get_visible():
            return
        waiting, self._settings_waiting = self._settings_waiting, []
        for file_name in waiting:
            self._settings_dialog(file_name)

    def flush_live(self):
        """Write a live change that is still waiting for its short delay."""
        if self._live_timer:
            GLib.source_remove(self._live_timer)
            self._flush_live()

    def relocalize(self, flush=True):
        """Show all text in the language chosen now, in the same window.

        Text is set when widgets are made, so the window content is built
        again. The window itself stays, with its position and size, and so
        do the active preset, the state "Undo All" goes back to, changes
        waiting for Apply, the shown values (without a wheelbase there is
        nothing to read them from again), the shown view and tab, the
        preferences window with its page, and the shown message. With a
        wheelbase, undo baselines and changes waiting for Apply come back
        only if the wheelbase is seen as before, read anew (the same
        folder and identity, slot, tuning menu, no change of state seen
        and no switch by the guard, none held, _context_now()), and only
        for tiles that can be used after that (a baseline only for a value
        read as it is shown); else they are dropped, never brought back
        later (F10). What decides about writing them stays the guard's.

        flush False: a live change still waiting isn't written first (after
        an import that stopped partway, which begins only with none
        waiting: nothing is written for showing it).
        """
        if flush:
            self.flush_live()
        values = {a: r.get() for a, r in self.rows.items()}
        baselines = {a: r.baseline for a, r in self.rows.items()}
        preset_baselines = set(self._preset_baselines)
        pending = dict(self.pending)
        # What the wheelbase is now, to compare after reading it anew
        context = self._context_now() if not self._switch_held() else None
        # ... bound to what they were bound to: reading the wheelbase again
        # below drops it (_cancel_pending()), it comes back with them only
        expected = self._values_expected if pending else None
        active = (self.active_preset, self.active_values, self.preset_state,
                  dict(self.preset_adjusted))
        mode = self.tuning_mode
        mode_context = (mode.identity, mode.current)
        waiting = self._pending_preset      # the preset waiting for Apply
        view = self.views.get_visible_child_name()
        tab = self.tabs.get_visible_child_name()

        self.rows = {}
        self.pending = {}
        self._build_ui(view, tab)
        self._refresh_device_state()
        self._rebuild_axes_list()
        self._update_inputs()
        self._update_permission_row()
        self.games_page.set_running(self._game_watch.shown())

        if not self.device_path:
            for attr_id, row in self.rows.items():
                if attr_id in values:
                    row.set(values[attr_id])
        # Seen as before (F10): read anew in the same state, nothing seen
        # change between, no switch held; without a wheelbase as before
        same = (context is not None and self._context_now() == context
                and self._read_context == self._context_now()
                and not self._switch_held())
        for attr_id, row in self.rows.items():
            if baselines.get(attr_id) is None or not row.row.get_sensitive():
                continue
            if attr_id in preset_baselines and attr_id not in self._preset_baselines:
                continue
            if self.device_path and not (
                    same and self.value_states.get(attr_id, (None, None))[0]
                    == OBSERVED and attr_id not in self._shown_otherwise):
                continue
            row.set_baseline(baselines[attr_id])
        if (pending and expected is not None and self.device_path
                and not self.writable and same):
            dropped = []
            for attr_id, value in pending.items():
                row = self.rows.get(attr_id)
                if row is None or not row.row.get_sensitive():
                    dropped.append(attr_id)
                    continue
                row.set(value)
                self._shown_otherwise.discard(attr_id)
                self.pending[attr_id] = row.get()
            if dropped:
                log.info("Unapplied changes dropped, their tiles can't be "
                         "used now: %s", ", ".join(dropped))
            # Still bound to the wheelbase as it was when they were changed:
            # writing them checks that again, nothing is bound anew
            self._values_expected = expected if self.pending else None
            self._update_pending_bar()
        elif pending:
            log.info("Unapplied changes dropped: the wheelbase isn't seen as "
                     "before: %s", ", ".join(pending))
            if expected is not None and self.device_path and not self._switch_held():
                if expected.identity != mode.identity:
                    self._notify_discarded_tuning_changes(binding_lost=True)
                elif (mode_context[0] == mode.identity and mode_context[1] is not None
                      and mode.current is None):
                    self._notify_discarded_tuning_changes(binding_lost=False)
        if active[0] is not None and (same or not self.device_path):
            if active[2] == CHECKING_STATE and self._preset_check is None:
                active = (*active[:2], UNCONFIRMED_STATE, active[3])
            if (active[2] in (APPLIED_STATE, LIMITED_STATE)
                    and self.preset_state == UNCONFIRMED_STATE):
                active = (*active[:2], UNCONFIRMED_STATE, active[3])
            self._set_active_preset(*active)
            if self.device_path and (self._mode_needs_read
                                     or mode_context != (mode.identity, mode.current)):
                self._preset_mode_unknown()
            # Not known to be applied with a setting of it not read (O-3)
            self._preset_unobserved(a for a, (state, _c) in self.value_states.items()
                                    if state == UNOBSERVED)
        else:
            self._update_preset_indicator()
        # Still waiting as placed if all of it is pending again as it was,
        # and nothing else of it changed (the slot read again, e.g.)
        if (waiting is not None and self.pending == pending
                and self._pending_preset_valid(waiting)):
            self._pending_preset = waiting
        app = self.get_application()
        if app is not None and hasattr(app, "tray"):
            app.tray.relocalize()           # menu texts in the new language
        log.info("Window rebuilt; kept preset %s, %d unapplied changes",
                 active[0].name if active[0] else "none", len(self.pending))

    def _on_close(self, window):
        app = self.get_application()
        # Not with the tray icon not known to be shown (_tray_unsure): then
        # closing quits, as without running in the background
        if not self._shut_down and app is not None and not self._tray_unsure \
                and app.runs_in_background():
            self.go_to_background()
            return True                     # keep running, without window
        if not self._shut_down and app is not None and self._unsaved_preset_changes():
            app.quit_all()                  # asks to save the preset first
            return True
        self.shut_down()
        return False

    def shut_down(self):
        """Stop watching for good, before quitting."""
        if self._shut_down:
            return
        self._shut_down = True
        self._drop_apply_offer()
        self.diagnostics_page.leave()
        self.flush_live()
        self.games_page.key_entry.flush()   # an API key still being typed
        GLib.source_remove(self._watch)
        GLib.source_remove(self._games_watch)
        self.answers.close()
        self.inputs.stop()

    # -----------------------------------------------------------------------
    # Running in the background
    # -----------------------------------------------------------------------
    def go_to_background(self, announce=True):
        """Hide the window but keep applying the presets of games.

        Watching the wheelbase and the games goes on; the live input
        display stops, nobody sees it.
        """
        self.diagnostics_page.leave()
        self.flush_live()
        self.games_page.key_entry.flush()
        self._in_background = True
        self.inputs.stop()
        self.set_visible(False)
        log.info("Running in the background")
        if announce and not config.get_setting("background_hint_shown"):
            config.set_setting("background_hint_shown", True, automatic=True)
            self._desktop_notify(
                "background", _("Understeer runs in the background"),
                _("It applies the presets of your games when they start. "
                  "Open or quit it with its icon in the system tray."))

    def _desktop_notify(self, key, title, body, button=None):
        """A notification of the desktop; clicking it opens the window.
        button: (label, action, its target), for one more thing to do."""
        note = Gio.Notification.new(title)
        note.set_body(body)
        # Else a click on it isn't reported, e.g. by KDE
        note.set_default_action("app.open-window")
        # Without an installed .desktop file the desktop knows no icon
        if APP_ICON.is_file():
            note.set_icon(Gio.FileIcon.new(Gio.File.new_for_path(str(APP_ICON))))
        if button is not None:
            note.add_button_with_target(*button)
        self.get_application().send_notification(key, note)

    def show_again(self, token=None):
        """Show the window (again). token: Wayland activation token."""
        if token:
            self.set_startup_id(token)
        offer = self._drop_apply_offer()
        if self._in_background:
            self._in_background = False
            log.info("Window shown again")
            self._start_inputs()
            self.diagnostics_page.shown_changed()
            # Not over changes that wait for Apply, e.g. the preset of a
            # game that started meanwhile
            if not self.pending:
                self._reload_from_device()
            # What the notification offered is offered here instead
            if (offer is not None and self._offer_holds(offer.path)
                    and not self._tuning_edits_blocked()):
                self._notify_not_written()
        self.present()
        GLib.idle_add(lambda: self._show_news() and False)   # after an update
        GLib.idle_add(lambda: self._start_update_check() and False)

    # -----------------------------------------------------------------------
    # Layout
    # -----------------------------------------------------------------------
    def _build_ui(self, view=None, tab=None):
        """Build the window content; again after the language changed.

        The message overlay holds no text and stays, so a shown message
        survives a rebuild. So do the breakpoints for smaller windows, which
        only call _set_medium() and _set_narrow().
        """
        if not hasattr(self, "toasts"):
            self.toasts = Adw.ToastOverlay()
            self.set_content(self.toasts)
            self._narrow = self._medium = self._low = False
            # Below the width the four views need side by side: icons
            # above their names. Added first: of two that match, the one
            # added last applies.
            medium = Adw.Breakpoint.new(
                Adw.BreakpointCondition.parse("max-width: 1020sp"))
            medium.connect("apply", lambda b: self._set_medium(True))
            medium.connect("unapply", lambda b: self._set_medium(False))
            self.add_breakpoint(medium)
            bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 640sp"))
            bp.connect("apply", lambda b: self._set_narrow(True))
            bp.connect("unapply", lambda b: self._set_narrow(False))
            self.add_breakpoint(bp)
            low = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(
                "max-width: 640sp and max-height: 640sp"))
            low.connect("apply", lambda b: self._set_narrow(True, low=True))
            low.connect("unapply", lambda b: self._set_narrow(False))
            self.add_breakpoint(low)

        self._group_summaries = []
        content_view = Adw.ToolbarView()
        self.header = header = Adw.HeaderBar()
        content_view.add_top_bar(header)

        self.slot_dropdown = Gtk.DropDown.new_from_strings(
            [_("Slot {n}").format(n=i) for i in range(1, SLOTS + 1)])
        # Slot names are the user's: short on the button, whole in the list
        self.slot_dropdown.set_factory(label_factory(chars=16, least=6))
        self.slot_dropdown.set_list_factory(label_factory(in_list=True))
        self.slot_dropdown.set_tooltip_text(
            _("Tuning slot on the wheelbase that is being edited"))
        self._slot_handler = self.slot_dropdown.connect(
            "notify::selected", lambda widget, _pspec:
            self._on_slot_selected() if widget is self.slot_dropdown else None)
        header.pack_start(self.slot_dropdown)

        # The active preset's name, ending in "…" when long. Asks for less
        # than the slot: with a wide font the header didn't fit otherwise
        self.preset_label = name_label(
            Gtk.Label(label=_("Presets"), width_chars=4), chars=24)
        self.preset_button = Gtk.MenuButton(
            child=self.preset_label, always_show_arrow=True)
        self.preset_button.set_tooltip_text(_("Apply or save a preset"))
        header.pack_start(self.preset_button)

        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic",
                                  primary=True)
        menu_btn.set_tooltip_text(_("Main Menu"))
        menu = Gio.Menu()
        device = menu_section(menu_btn, "device")
        device.append(_("Reload from Device"), "win.reload")
        device.append(_("Save as Preset…"), "win.save-preset")
        menu.append_section(None, device)
        app = menu_section(menu_btn, "app")
        app.append(_("Preferences"), "win.preferences")
        app.append(_("Report a Problem…"), "win.report")
        app.append(_("What's New"), "win.whats-new")
        app.append(_("About Understeer"), "win.about")
        menu.append_section(None, app)
        quit_section = menu_section(menu_btn, "quit")
        quit_section.append(_("Quit"), "app.quit")
        menu.append_section(None, quit_section)
        menu_btn.set_menu_model(menu)
        header.pack_end(menu_btn)

        self.undo_btn = Gtk.Button(icon_name="edit-undo-symbolic")
        self.undo_btn.set_tooltip_text(
            _("Undo all changes since the values were loaded or a preset "
              "was applied"))
        self.undo_btn.set_action_name("win.undo-all")
        header.pack_end(self.undo_btn)

        self.banner = Adw.Banner()
        self.banner.connect("button-clicked", lambda b: self._on_banner_button())
        content_view.add_top_bar(self.banner)
        self._build_update_banner(content_view)

        self.views = Adw.ViewStack()
        content_view.set_content(self.views)
        self.switcher = Adw.ViewSwitcher(stack=self.views,
                                         policy=Adw.ViewSwitcherPolicy.WIDE)
        # In a narrow window the views move to a bar at the bottom and the
        # title shows the status instead, without the name of the app: the
        # slot and the preset need the room.
        self.window_title = Adw.WindowTitle()
        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.views)

        # Shown instead of live writing when there is no write access
        self.pending_bar = Gtk.ActionBar()
        self.pending_label = Gtk.Label(xalign=0, wrap=True)
        self.pending_bar.pack_start(self.pending_label)
        self.apply_btn = Gtk.Button(label=_("Apply"))
        self.apply_btn.add_css_class("suggested-action")
        self.apply_btn.connect("clicked", lambda b:
                               self._apply_pending_from_ui() if b is self.apply_btn else None)
        discard_btn = Gtk.Button(label=_("Discard"))
        discard_btn.set_action_name("win.undo-all")
        self.pending_bar.pack_end(self.apply_btn)
        self.pending_bar.pack_end(discard_btn)
        self.pending_bar.set_revealed(False)
        content_view.add_bottom_bar(self.pending_bar)
        content_view.add_bottom_bar(self.switcher_bar)

        old = self.diagnostics_page
        if old is not None:
            old.leave()         # no LED test goes on in the old widgets
        self.diagnostics_page = DiagnosticsPage(self, old and old.tab)
        builders = {"tuning": self._build_tuning_view,
                    "presets": self._build_presets_page,
                    "games": self._build_games_page,
                    "diagnostics": lambda: self.diagnostics_page.view}
        for key, title, icon in VIEWS:
            self.views.add_titled_with_icon(builders[key](), key, _(title), icon)
        self._build_preferences()

        self._rebuild_preset_menu()
        # Choose view and tab before the content is shown, so a rebuild
        # doesn't show the first ones for a moment.
        self.views.set_visible_child_name(view or VIEWS[0][0])
        # Choosing tiles ends on another page
        self.views.connect("notify::visible-child-name",
                           lambda *a: self._stop_choosing())
        self.views.connect("notify::visible-child-name",
                           lambda *a: self.diagnostics_page.shown_changed())
        self.diagnostics_page.shown_changed()
        if tab:
            self.tabs.set_visible_child_name(tab)
        self._set_narrow(self._narrow, self._low)
        self._set_medium(self._medium)
        self.toasts.set_child(content_view)
        self._apply_layout()        # the tiles are new
        for update in self._group_summaries:
            update()

    def _set_medium(self, medium):
        self._medium = medium
        self.switcher.set_policy(Adw.ViewSwitcherPolicy.NARROW if medium
                                 else Adw.ViewSwitcherPolicy.WIDE)

    def _set_narrow(self, narrow, low=False):
        """narrow: the views in a bar at the bottom, one thing below the
        other. low: with little height too, so the live strip leaves out the
        pedals (they are on their tab as well), else a banner or the changes
        to apply push that bar out of the window."""
        self._narrow, self._low = narrow, low
        self.header.set_title_widget(self.window_title if narrow else self.switcher)
        self.switcher_bar.set_reveal(narrow)
        self.status_label.set_visible(not narrow)   # the title shows it then
        self.live_strip.set_orientation(Gtk.Orientation.VERTICAL if narrow
                                        else Gtk.Orientation.HORIZONTAL)
        self.live_divider.set_orientation(Gtk.Orientation.HORIZONTAL if narrow
                                          else Gtk.Orientation.VERTICAL)
        self.live_divider.set_visible(not low)
        self.strip_pedals.set_visible(not low)
        self._place_preset_head(low)
        for tile in self.rows.values():
            tile.set_narrow(narrow)
        layout.update_columns()     # the tiles have other minimum widths

    def _build_tuning_view(self):
        """Live input on top, the settings below in tabs."""
        top = layout.margins(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6),
                             12, ("top", "start", "end"))
        top.append(self._build_live_strip())

        self.tabs = Gtk.Stack(vexpand=True)
        self.tabs.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        tab_row = layout.tab_row(self.tabs, [
            (key, _(title), self._build_tab(key)) for key, title in TABS])
        self.status_label = Gtk.Label(hexpand=True, xalign=1)
        self.status_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.status_label.add_css_class("dim-label")
        self.status_label.set_margin_end(6)
        tab_row.append(self.status_label)
        top.append(tab_row)
        self.tuning_status = Gtk.Label(xalign=0, wrap=True,
                                      wrap_mode=Pango.WrapMode.WORD_CHAR,
                                      visible=False)
        top.append(self.tuning_status)

        clamp = layout.content_clamp(top)
        view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        view.append(clamp)
        view.append(self.tabs)
        return view

    def _build_tab(self, tab):
        page, column = layout.scroll_page()
        if tab == "pedals":
            self._build_live_pedals(column)
        grids = {}
        shared = layout.columns()       # the groups of a tab line up
        # At most four per row: a group has up to four tiles, so in a wide
        # window they get wider (longer sliders) instead of leaving a gap
        for s in SETTINGS:
            if s["page"] != tab:
                continue
            if s["group"] not in grids:
                grids[s["group"]] = layout.tile_grid(max_per_line=4,
                                                     columns=shared)
                if s["group"] in ADVANCED_GROUPS:
                    self._advanced_group(column, s["group"], grids[s["group"]])
                else:
                    layout.section(column, _(s["group"]))
                    column.append(grids[s["group"]])
            tile = SettingTile(s, self._on_setting_changed)
            self.rows[s["id"]] = tile
            tile.on_state = self._update_undo
            if s.get("quick"):
                tile.add_extra(self._quick_angle_buttons(tile))
            grids[s["group"]].append(tile.card)
        for tile in self.rows.values():
            if tile.setting["page"] == tab and tile.setting["group"] in ADVANCED_GROUPS:
                tile.value_label.connect("notify::label", lambda *a: [
                    update() for update in self._group_summaries])
        return page

    def _advanced_group(self, column, group, grid):
        """A folded group: one line with its values, opened by a click."""
        button = Gtk.Button()
        button.add_css_class("card")
        button.add_css_class("advanced-toggle")
        button.set_margin_top(12)
        line = Gtk.Box(spacing=12)
        arrow = Gtk.Image.new_from_icon_name("pan-end-symbolic")
        title = Gtk.Label(label=_("{group} (advanced)").format(group=_(group)))
        title.add_css_class("heading")
        summary = Gtk.Label(xalign=0, hexpand=True)
        summary.set_ellipsize(Pango.EllipsizeMode.END)
        summary.add_css_class("dim-label")
        for w in (arrow, title, summary):
            line.append(w)
        button.set_child(line)
        revealer = Gtk.Revealer(child=grid)
        grid.set_margin_top(12)
        revealer.set_reveal_child(group in self._open_groups)
        arrow.set_from_icon_name("pan-down-symbolic" if group in self._open_groups
                                 else "pan-end-symbolic")

        def toggle(_button):
            show = not revealer.get_reveal_child()
            revealer.set_reveal_child(show)
            arrow.set_from_icon_name("pan-down-symbolic" if show else "pan-end-symbolic")
            (self._open_groups.add if show else self._open_groups.discard)(group)

        def update(*_args):
            tiles = [t for t in self.rows.values() if t.setting["group"] == group]
            summary.set_label(" · ".join(
                f"{_(t.setting['label'])} {t.value_label.get_label()}" for t in tiles))

        button.connect("clicked", toggle)
        self._group_summaries.append(update)
        column.append(button)
        column.append(revealer)

    def _quick_angle_buttons(self, tile):
        setting = tile.setting

        def choose(tile, _button, value):
            if self.rows.get(setting["id"]) is tile and tile.row.is_sensitive():
                self._set_setting(setting["id"], value)

        box = Gtk.Box(homogeneous=True)
        box.add_css_class("linked")
        box.add_css_class("quick-select")
        box.set_tooltip_text(_("Quick Select"))
        for value in setting["quick"]:
            b = Gtk.Button(label=f"{value}°")
            b.connect("clicked", weakly(tile, choose), value)
            box.append(b)
        auto = Gtk.Button(label=_("Auto"))
        auto.set_tooltip_text(_("Use the maximum range of the wheelbase"))
        auto.connect("clicked", weakly(tile, choose), 0)
        box.append(auto)
        return box

    # -----------------------------------------------------------------------
    # About
    # -----------------------------------------------------------------------

    def _show_about(self):
        props = dict(
            application_name="Understeer",
            application_icon=APP_ID,
            version=session_log.version(),
            developer_name="JamDaBam",
            website=report.REPO_URL,
            issue_url=report.REPO_URL + "/issues",
            license_type=Gtk.License.GPL_3_0,
            debug_info=report.system_info(self.report_details()),
            debug_info_filename="understeer-debug.txt")
        # No release notes here: What's New in the main menu has them all.
        about = self.fit_dialog(Adw.AboutDialog(**props))
        about.add_link(_("All Versions on GitHub"),
                       report.REPO_URL + "/releases")

        def on_link(_dialog, uri):
            # "Report an Issue" opens our report window, which fills in the
            # details, instead of GitHub; on top, so closing it goes back
            # to About
            if uri != props["issue_url"]:
                return False
            ReportDialog(self)
            return True

        about.connect("activate-link", on_link)
        by = _("{name} by {author}")
        about.add_acknowledgement_section(_("Started as a fork of"), [
            by.format(name="SimPower (FanatecLinux)", author="BenryBoi")
            + " https://github.com/BenryBoi/FanatecLinux"])
        about.add_acknowledgement_section(_("Kernel driver"), [
            by.format(name="hid-fanatecff", author="gotzl")
            + " https://github.com/gotzl/hid-fanatecff"])
        about.present(self)

    def _announce_update(self):
        """After an update, show what is new: right away, or when the
        window is opened if Understeer started in the background. It only
        counts as seen once it was shown."""
        current = releases.plain_version(session_log.version())
        last = config.get_text("last_version")
        used = getattr(self.get_application(), "used_before", True)
        if releases.should_announce(current, last, used):
            log.info("Updated from %s to %s", last or "an older version", current)
            self._news = releases.versions_since(last, current)
            if self.get_visible() and not self._in_background:
                self._show_news()
        # Only released versions are remembered, not ones run from git.
        elif last != current and releases.has_notes(current):
            config.set_setting("last_version", current, automatic=True)

    def _show_news(self):
        """Show the news of an update that is still waiting to be seen."""
        if not self._news:
            return
        versions, self._news = self._news, []
        self._show_whats_new(versions)
        config.set_setting("last_version", versions[0], automatic=True)

    def _dialog_size(self):
        """The size of every big dialog: the same for all, growing with the
        window, so they are easy to read on a big screen. Libadwaita
        shrinks them in a small window."""
        width = self.get_width() or self.get_default_size()[0]
        height = self.get_height() or self.get_default_size()[1]
        return (max(DIALOG_MIN_WIDTH, min(DIALOG_MAX_WIDTH, int(width * 0.7))),
                max(DIALOG_MIN_HEIGHT, int(height * 0.85)))

    def fit_dialog(self, dialog):
        """Give a big dialog the size of _dialog_size(), before showing it."""
        width, height = self._dialog_size()
        dialog.set_content_width(width)
        dialog.set_content_height(height)
        return dialog

    def _show_whats_new(self, new=()):
        """The notes of every version, newest first, in a big dialog; the
        versions in new (those after an update) are marked as new."""
        current = releases.plain_version(session_log.version())
        versions = releases.all_versions()
        if releases.has_notes(current):         # not newer ones, e.g. from git
            versions = versions[versions.index(current):]
        language = i18n.current_language()
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                         margin_top=18, margin_bottom=24, margin_start=24,
                         margin_end=24)
        for n, version in enumerate(versions):
            title = Gtk.Label(label=f"Understeer {version}", xalign=0,
                              css_classes=["title-2"])
            heading = Gtk.Box(spacing=12)
            heading.append(title)
            if version in new:
                badge = Gtk.Label(label=_("New"), valign=Gtk.Align.CENTER,
                                  css_classes=["new-badge"])
                heading.append(badge)
            if n:
                heading.set_margin_top(18)
            column.append(heading)
            date = releases.release_date(version)
            if date:
                column.append(Gtk.Label(label=date_text(date), xalign=0,
                                        css_classes=["dim-label"]))
            for tag, content in releases.blocks(version, language):
                for text in (content if tag != "p" else [content]):
                    line = Gtk.Box(spacing=10)
                    if tag != "p":
                        line.append(Gtk.Label(label="•", valign=Gtk.Align.START,
                                              css_classes=["accent"]))
                    line.append(Gtk.Label(label=text, xalign=0, wrap=True,
                                          hexpand=True))
                    column.append(line)
        dialog = self.fit_dialog(Adw.Dialog(title=_("What's New")))
        clamp = Adw.Clamp(child=column, maximum_size=820)
        scroll = Gtk.ScrolledWindow(child=clamp,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)
        toolbar = Adw.ToolbarView(content=scroll)
        toolbar.add_top_bar(Adw.HeaderBar())
        dialog.set_child(toolbar)
        log.info("Showing what's new, new: %s", ", ".join(new) or "none")
        dialog.present(self)

    # -----------------------------------------------------------------------
    # Actions
    # -----------------------------------------------------------------------
    def _build_actions(self):
        def add(name, cb, param=None):
            action = Gio.SimpleAction.new(name, param)
            action.connect("activate", cb)
            self.add_action(action)
            return action

        add("reload", lambda *a: self._reload_from_device())
        add("save-preset", lambda *a: self._ask_preset_name())
        add("show-presets", lambda *a: self._select_page("presets"))
        add("preferences", lambda *a: self._show_preferences())
        add("about", lambda *a: self._show_about())
        add("whats-new", lambda *a: self._show_whats_new())
        add("report", lambda *a: ReportDialog(self))
        app = self.get_application()
        if app is not None:
            app.set_accels_for_action("win.preferences", ["<Control>comma"])
        self.apply_preset_action = add(
            "apply-preset", lambda a, p: self._ask_apply_preset(p.get_string()),
            GLib.VariantType.new("s"))
        self.apply_defaults_action = add(
            "apply-defaults", lambda *a: self._apply_values(
                SIM_DEFAULTS, _("Sim Racing Defaults")))
        for name, cb in (
                ("show-preset", self._show_preset),
                ("compare-preset", self._compare_preset),
                ("preset-versions", self._show_versions),
                ("edit-preset-note", self._ask_preset_note),
                ("delete-preset", lambda p: self._delete_presets([p])),
                ("export-preset", self._export_preset),
                ("copy-preset-text", lambda p: self._copy_preset(p, False)),
                ("copy-preset-json", lambda p: self._copy_preset(p, True)),
                ("share-community", self._show_share_community)):
            add(name, lambda a, p, cb=cb: cb(p.get_string()),
                GLib.VariantType.new("s"))
        add("import-preset", lambda *a: self._ask_import_preset())
        add("paste-preset", lambda *a: self._ask_paste_preset())
        add("show-library", lambda *a: self._show_library())
        self.undo_action = add("undo-all", lambda *a: self._undo_all())
        self.update_action = add("update-preset",
                                 lambda *a: self._update_active_preset())
        self.update_action.set_enabled(False)
        add("remove-preset-from-slot", lambda *a: self._remove_preset_from_slot())

    def _apply_layout(self):
        compact = self.layout == "compact"
        if compact:
            self.add_css_class("compact")
        else:
            self.remove_css_class("compact")
        for tile in self.rows.values():
            tile.set_compact(compact)
        layout.update_columns()     # the tiles have other minimum widths

    def _session_only(self):
        """A choice that works at once couldn't be saved (told by config):
        it holds until Understeer is closed."""
        self._notify(_("Not saved: {file} couldn't be written. The change "
                       "holds until Understeer is closed.").format(
                           file=config.APP_SETTINGS_FILE.name))

    def _set_layout(self, layout):
        self.layout = layout
        saved = config.set_setting("layout", layout)
        self._apply_layout()
        if not saved:
            self._session_only()

    def _set_language(self, language):
        if not config.set_setting("language", language):
            self._session_only()
        i18n.set_language(language)
        # Wait until the language menu has finished its signal: it is
        # replaced as well.
        GLib.idle_add(lambda: self.relocalize() and False)

    def _stop_choosing(self):
        for selection in (getattr(self, "preset_selection", None),
                          getattr(getattr(self, "games_page", None), "selection", None)):
            if selection is not None:
                selection.stop()

    def _select_page(self, key):
        """Show a view: "tuning", "presets" or "games"."""
        self.views.set_visible_child_name(key)

    # -----------------------------------------------------------------------
    # Device state
    # -----------------------------------------------------------------------
    def _refresh_device_state(self):
        if self.device_path:
            log.info("Wheelbase %s (model %s), %s", self.device_path,
                     model_id(self.device_path),
                     "writable" if self.writable else "no write access")
            log.info("Access: %s", describe_access(self.device_path))
            log.info("Rumble: %s", self.rumble_path or "not available")
        else:
            log.info("No wheelbase found")
        # Looked at only, for a hint (device.old_udev_rule())
        self._old_rule = old_udev_rule()
        if self._old_rule is not None:
            log.info("Udev rule %s: %s", OLD_UDEV_RULE_PATH,
                     {"understeer": "the one of an older Understeer",
                      "other": "not one of an older Understeer"}.get(
                          self._old_rule, "can't be checked"))
        self._read_interface()
        self._check_capabilities(follow_mode=False)
        self.wheel = wheel_info(self.device_path) if self.device_path else {}
        if self.wheel.get("base_firmware") is not None or self.wheel.get("rim_id"):
            log.info("Wheel: %s", self._wheel_text())
        self._apply_steering_range()
        self._show_wheel_info()
        self._update_banner()
        self._update_slot_switch()
        self.rumble_group.set_sensitive(bool(self.rumble_path))
        self._load_slot_names()
        if not self._check_tuning_mode():
            self._load_from_device()

    def _read_interface(self):
        """Look at the tuning interface of the wheelbase (device.
        slot_interface(), metadata only); True if it is another than the
        one seen before."""
        found = slot_interface(self.device_path) if self.device_path else None
        if found == self.interface:
            return False
        if found not in (None, INTERFACE_OK):
            log.warning("Tuning interface of the driver: %s, tuning changes "
                        "are locked", found)
        elif found == INTERFACE_OK and self.interface is not None:
            log.info("Tuning interface of the driver: ok")
        self.interface = found
        return True

    def _follow_interface(self):
        """Another tuning interface in the same folder: nothing known before
        holds, everything is read anew, True then. In another folder under
        the same path only the interface is taken: _check_tuning_mode()
        follows that."""
        if not self.device_path or not os.path.isdir(self.device_path):
            return False    # gone: _check_plugged() follows that
        if not self._read_interface():
            return False
        self._update_banner()
        if tuning_identity(self.device_path) != self.tuning_mode.identity:
            self._update_mode_switch()
            return False
        self._device_changed()
        self._load_from_device()
        self._update_mode_switch()
        return True

    def _interface_blocked(self):
        """Whether the tuning interface of the wheelbase isn't the one
        Understeer writes to, as far as can be told: no tuning value, slot
        or tuning menu may be changed then, and the slot it reports isn't
        taken for certain (older drivers number slots one off). Reading and
        saving presets go on; what isn't tuning (LEDs, display) has checks
        of its own."""
        return bool(self.device_path) and self.interface != INTERFACE_OK

    def _interface_notice(self):
        if self.interface == INTERFACE_OUTDATED:
            return _("Changing tuning settings needs a newer hid-fanatecff "
                     "driver with the tuning interface of 0.3.0 or newer. "
                     "Values can still be read. See “Updating the driver” in "
                     "the README on GitHub.")
        return _("Understeer can't reliably use the tuning interface of this "
                 "driver, so changes to tuning settings, slots and the tuning "
                 "menu are locked. See “Updating the driver” in the README on "
                 "GitHub for what the driver needs.")

    def _apply_steering_range(self):
        """Let the steering angle go as far as the wheelbase allows."""
        if self.device_path:
            self.angle_max, self.angle_auto = steering_range(self.device_path)
            log.info("Steering angle up to %d°, Auto reported as %s",
                     self.angle_max, self.angle_auto)
        else:
            self.angle_max, self.angle_auto = SETTINGS_BY_ID["SEN"]["hi"], None
        if "SEN" in self.rows:
            # Without a wheelbase Auto can be chosen, e.g. for a preset
            self.rows["SEN"].set_upper(self.angle_max, not self.device_path
                                       or self.angle_auto is not None)

    def _read_state(self, attr_id):
        """(state, value, error) of a setting read from the wheelbase now,
        strictly (device.read_value_strict()): VALUE_READY with the value
        as the app shows it (Auto of the steering angle as 0, the value
        the app writes for it), only for a number the driver takes for it
        (settings.plausible(), looked at before Auto becomes 0); one it
        doesn't take is VALUE_INVALID, never cut or replaced. While the
        driver shows a value the wheelbase didn't take, the one it has
        instead (answers.Answers). Reads only."""
        state, value, error = read_value_strict(self._attr_file(attr_id))
        if state != VALUE_READY:
            return state, None, error
        value = self.answers.value(attr_id, value)
        if not plausible(attr_id, value, self.angle_max, self.angle_auto):
            log.info("Not a value the driver takes for %s: %s", attr_id, value)
            return VALUE_INVALID, None, None
        if attr_id == "SEN" and value == self.angle_auto:
            return VALUE_READY, 0, None
        return VALUE_READY, value, None

    def _not_taken(self):
        """{id: (value written, value kept)} of the settings the wheelbase
        didn't take, as the app shows values (_read_state())."""
        return {a: tuple(self._auto_as_0(a, v) for v in values)
                for a, values in self.answers.not_taken.items()}

    def _auto_as_0(self, attr_id, value):
        return 0 if attr_id == "SEN" and value == self.angle_auto else value

    def _show_not_taken(self):
        """Tell on each tile whether the wheelbase didn't take its value."""
        not_taken = self._not_taken() if self.device_path else {}
        for attr_id, row in self.rows.items():
            row.set_note(*not_taken.get(attr_id, ()))

    @staticmethod
    def _cause_of(state, error):
        """Why a value read (_read_state()) isn't one: an UNOBSERVED cause."""
        if state == VALUE_INVALID:
            return INVALID_VALUE
        if state == VALUE_MISSING:
            return MISSING_UNCONFIRMED
        if error in (errno.EACCES, errno.EPERM):
            return NO_PERMISSION
        return READ_ERROR

    def _set_value_state(self, attr_id, state, cause=None, value=None):
        """The one place where what is known of the value of attr_id
        changes (I1): its state and cause, device_values (value if
        OBSERVED, else None) and its tile (usable or not, and why). Sets
        no value on the tile, no baseline, writes and reads nothing."""
        if state == OBSERVED:
            cause = None
        else:
            value = None
            # No value read to stand in for any more (D1: the tile shows
            # what was written, a target, not one read)
            self._shown_otherwise.discard(attr_id)
        self.value_states[attr_id] = (state, cause)
        self.device_values[attr_id] = value
        row = self.rows.get(attr_id)
        if row is not None:
            row.set_state(state, cause)

    def _show_observed(self, attr_id, value):
        """Show value, read from the wheelbase, on the tile of attr_id,
        silently. True if the tile shows it as it is; else it shows another
        value it has (a stand-in, e.g. one off its steps): kept in
        _shown_otherwise until the tile is set otherwise, never a baseline,
        never saved, never in sync."""
        row = self.rows[attr_id]
        row.set(value)
        if row.get() == value:
            self._shown_otherwise.discard(attr_id)
            return True
        self._shown_otherwise.add(attr_id)
        log.info("Tile %s can't show %s read from the driver, shows %s",
                 attr_id, value, row.get())
        return False

    def _context_now(self):
        """What values read now are bound to: (folder, its identity
        (device.tuning_identity()), slot, tuning menu, changes of state the
        app's guard saw, switches it wrote), None without a wheelbase or
        the app's guard: then nothing read before can be told to still
        hold. Reads the folder's identity only; changes nothing."""
        guard = self._guard()
        mode = self.tuning_mode
        if (guard is None or not self.device_path or mode.current is None
                or self._mode_needs_read):
            return None
        identity = tuning_identity(self.device_path)
        if identity is None or identity != mode.identity:
            return None
        return (self.device_path, identity,
                self.device_values.get("SLOT"), mode.current,
                guard.observed, guard.switches)

    def _still_bound(self):
        """Whether the values read in the last full read are still bound to
        the wheelbase as it is now, with no switch held."""
        context = self._value_read_context()
        return (context is not None and context == self._read_context
                and not self._switch_held())

    def _verification_context(self):
        """Check the device, slot and mode now, against the last full read.
        None on Auto: nothing is written there, so nothing is applied or
        confirmed, nor shown on the display for it."""
        if (self._shut_down or not self._tuning_context_ready()
                or self._values_read_only()):
            return None
        sample = sample_tuning(self.device_path)
        self._observe_state()
        context = self._context_now()
        if (sample is not None and context is not None and context == self._read_context
                and sample[1:] == context[1:4]):
            return context, self._guard().generation(self.device_path)
        return None

    def _keep_preset_baselines(self, ids):
        """A reload in the same context must not promote a write's cache."""
        if self._preset_write_context != self._read_context:
            self._preset_write_ids.clear()
        self._preset_write_context = self._read_context
        self._preset_write_ids.update(ids)

    def _invalidate_preset_baseline(self, attr_id):
        if attr_id in self._preset_baselines:
            del self._preset_baselines[attr_id]
            self.rows[attr_id].set_baseline(None)

    def _value_read_context(self):
        """Bind reads also when this device has no mode attribute."""
        mode = self.tuning_mode
        if mode.path is not None:
            return self._context_now()
        guard = self._guard()
        slot = self.device_values.get("SLOT")
        if (guard is None or self._mode_needs_read or slot is None
                or mode.identity is None
                or tuning_identity(self.device_path) != mode.identity):
            return None
        return (self.device_path, mode.identity, slot, None,
                guard.observed, guard.switches)

    def _load_slot_names(self):
        self.model = model_id(self.device_path) if self.device_path else None
        self.slot_names = config.load_slot_names(self.model) if self.model else {}
        self.standard_slot_names = (config.load_slot_names(
            self._standard_names_key()) if self.model else {})
        self._show_slot_name_rows()
        self._filling_slot_names = True
        try:
            for n, entry in self.slot_name_rows.items():
                entry.set_text(self.slot_names.get(n, ""))
            for n, entry in self.standard_name_rows.items():
                entry.set_text(self.standard_slot_names.get(n, ""))
        finally:
            self._filling_slot_names = False
        self.slot_names_group.set_sensitive(self.model is not None)
        self.standard_names_group.set_sensitive(self.model is not None)
        self._update_slot_dropdown()

    def _standard_names_key(self):
        """Where the names of the slots of the Standard menu are kept: next
        to those of the model, under a key of their own."""
        return f"{self.model} standard"

    def _show_slot_name_rows(self):
        """One name row per slot of the connected wheelbase, and one for
        its Auto setup (slot 0)."""
        for n in range(0, self.slot_count + 1):
            if n not in self.slot_name_rows:
                entry = Adw.EntryRow(title=_("Auto") if n == 0
                                     else _("Slot {n}").format(n=n))
                self._filling_slot_names = True
                try:
                    entry.set_text(self.slot_names.get(n, ""))
                finally:
                    self._filling_slot_names = False
                entry.connect("changed", lambda e, n=n:
                              self._on_slot_name_changed(n, e.get_text()))
                self.slot_name_rows[n] = entry
                self.slot_names_group.add(entry)
        for n, entry in self.slot_name_rows.items():
            entry.set_visible(n <= self.slot_count)

    def _menu_slots(self):
        """The slots the slot menu lists, in its order, Auto first: those
        of the tuning menu in its mode that the wheelbase may be switched
        to (device.slots_in_menu()), and the one it is on if it isn't one
        of them: Auto in the Advanced menu of a model not shown to take a
        switch to it, listed as the state it is read in, not as a choice
        (_on_slot_selected() takes no switch to it)."""
        mode = self.tuning_mode.current
        if mode is None or self._interface_blocked():
            return []
        slots = slots_in_menu(mode, self.slot_count, self._auto_offered())
        current = self.device_values.get("SLOT")
        if current is not None and current not in slots:
            if current == AUTO:
                slots.insert(0, current)
            else:
                slots.append(current)
        return slots

    def _auto_offered(self):
        """Whether Auto may be offered as a slot to switch to in the Advanced
        menu of the wheelbase the window is bound to (device.
        advanced_auto_offered(): only a model shown to take it)."""
        identity = self.tuning_mode.identity
        return bool(identity) and advanced_auto_offered(identity[3])

    def _read_slot(self):
        """The slot the wheelbase is on, read now and strictly
        (device.read_slot_strict()): 0 only for "auto", else 1 to MAX_SLOT;
        None if the driver isn't ready (-1), it can't be read or holds
        anything else (0 too): never taken for Auto."""
        state, slot = read_slot_strict(self._attr_file("SLOT"), MAX_SLOT)
        return slot if state == SLOT_READY else None

    def _update_slot_switch(self):
        """Enable slot choice in an observed context with no switch held:
        Auto is one (_tuning_context_ready()); whether its values may be
        edited is another matter (_tuning_edits_blocked())."""
        self.slot_dropdown.set_sensitive(self._tuning_context_ready())

    def _tuning_context_ready(self):
        mode = self.tuning_mode
        return (self.device_path is not None and mode.current is not None
                and self.device_values.get("SLOT") in observable_slots(
                    mode.current, self.slot_count)
                and not self._mode_needs_read and not self._slot_unsure
                and not self._interface_blocked()
                and not self._switch_held() and mode.identity is not None
                and tuning_identity(self.device_path) == mode.identity)

    def _on_slot_name_changed(self, n, text, standard=False):
        if self._filling_slot_names or self.model is None:
            return
        names = self.standard_slot_names if standard else self.slot_names
        rows = self.standard_name_rows if standard else self.slot_name_rows
        if not config.save_slot_name(self._standard_names_key() if standard
                                     else self.model, n, text):
            # Not saved (told by config): the name in use stays; the row
            # keeps what was typed, marked, to try again by typing
            if n in rows:
                rows[n].add_css_class("error")
            self._notify(_("Not saved: {file} couldn't be written.").format(
                file=config.SLOT_NAMES_FILE.name))
            return
        if n in rows:
            rows[n].remove_css_class("error")
        if text.strip():
            names[n] = text.strip()
        else:
            names.pop(n, None)
        self._update_slot_dropdown()

    def _slot_label(self, n):
        """The name of slot n in the mode the tuning menu is in."""
        if self.tuning_mode.current is False and n in STANDARD_SLOTS:
            return self.standard_slot_names.get(n) or (
                _("Auto") if n == 0 else _("Custom"))
        return self.slot_names.get(n) or (
            _("Auto") if n == 0 else _("Slot {n}").format(n=n))

    def _update_slot_dropdown(self):
        """List the slots of the menu and select the one the wheelbase is
        on. Changing the list must not switch the slot on the wheelbase."""
        self._slot_list = self._menu_slots()
        labels = [self._slot_label(n) for n in self._slot_list]
        if not labels:
            labels = [_("The tuning slot is unavailable.")]
        model = self.slot_dropdown.get_model()
        current = self.device_values.get("SLOT")
        with self.slot_dropdown.handler_block(self._slot_handler):
            if [model.get_string(i) for i in range(model.get_n_items())] != labels:
                model.splice(0, model.get_n_items(), labels)
            selected = Gtk.INVALID_LIST_POSITION if self._slot_list else 0
            if current in self._slot_list:
                selected = self._slot_list.index(current)
            self.slot_dropdown.set_selected(selected)

    def _update_banner(self):
        if not self.device_path:
            self.banner.set_title(
                _("No Fanatec wheelbase found. Check that it is switched on "
                  "and the hid-fanatecff driver is loaded."))
            self.banner.set_button_label(_("Retry"))
            self.banner.set_revealed(True)
        elif self._interface_blocked():
            self.banner.set_title(self._interface_notice())
            self.banner.set_button_label(None)
            self.banner.set_revealed(True)
        elif not self.writable:
            mode, group = permission_hint(self.device_path)
            if mode == "join":
                self.banner.set_title(_(
                    "No write access to the wheelbase settings. Join the "
                    "“{group}” group to tune live.").format(group=group))
                self.banner.set_button_label(_("Join Group"))
            elif mode == "relogin":
                self.banner.set_title(_(
                    "Log out and back in to finish joining the “{group}” "
                    "group. Until then, changes can't be written.").format(
                        group=group))
                self.banner.set_button_label(None)
            else:
                # Joining can't help: nothing is offered, no rule of our own
                self.banner.set_title(_(
                    "No write access to the wheelbase settings: the udev rule "
                    "of hid-fanatecff doesn't give it to the “{group}” group "
                    "here.").format(group=GAMES_GROUP))
                self.banner.set_button_label(None)
            self.banner.set_revealed(True)
        else:
            self.banner.set_revealed(False)
        self._update_permission_row()

    def _permission_mode(self):
        """(kind, group, about, complete) or None if nothing is missing.
        about "settings": kind and group as device.permission_hint() says,
        complete True. about "inputs": as device.input_permission_hint()
        says for the input devices that can't be read."""
        if self.device_path and not self.writable:
            return (*permission_hint(self.device_path), "settings", True)
        if self.inputs.denied:
            kind, group, complete = input_permission_hint(self.inputs.denied)
            return kind, group, "inputs", complete
        return None

    def _update_permission_row(self):
        mode = self._permission_mode()
        old_rule = getattr(self, "_old_rule", None)
        self.perm_row.set_visible(mode is not None or old_rule is not None)
        kind, group, about, complete = mode or (None, None, None, True)
        lines = []
        if about == "inputs" and kind == "join":
            if complete:
                lines.append(_(
                    "No read access to input devices of the wheel. They "
                    "belong to the “{group}” group, which may read them, and "
                    "your user is not in it.").format(group=group))
            else:
                lines.append(_(
                    "No read access to input devices of the wheel. Joining "
                    "the “{group}” group gives access to some of them, not "
                    "to all: for the others it doesn't help, or that can't "
                    "be checked.").format(group=group))
            self.perm_btn.set_label(_("Join Group"))
        elif kind == "join":
            lines.append(_(
                "Your user is not in the “{group}” group that the "
                "hid-fanatecff driver uses for the tuning settings.").format(
                    group=group))
            self.perm_btn.set_label(_("Join Group"))
        elif kind == "relogin":
            lines.append(_(
                "Log out and back in to finish joining the “{group}” "
                "group.").format(group=group))
            if about == "inputs" and not complete:
                lines.append(_(
                    "Even then, not every input device of the wheel can be "
                    "read: for some of them the group doesn't help, or that "
                    "can't be checked."))
        elif kind == "driver":
            lines.append(_(
                "The udev rule of hid-fanatecff gives the “{group}” group "
                "access to the wheelbase. Here it is missing or doesn't "
                "apply: install the driver as its instructions say, then "
                "connect the wheelbase again.").format(group=GAMES_GROUP))
        elif kind == "none":
            # Input devices joining can't help for: nothing is offered
            lines.append(_(
                "No read access to input devices of the wheel. Joining the "
                "“{group}” group wouldn't help here, or that can't be "
                "checked.").format(group=GAMES_GROUP))
        # Only told: nothing is ever changed or removed from here
        if old_rule == "understeer":
            lines.append(_(
                "{path} is a udev rule an older version of Understeer "
                "installed. Depending on its version, it changes access to "
                "the wheelbase beside the rule of hid-fanatecff. It isn't "
                "needed any more; the README tells how to check it and "
                "remove it by hand.").format(path=OLD_UDEV_RULE_PATH))
        elif old_rule == "other":
            lines.append(_(
                "{path} is not a udev rule of an older version of "
                "Understeer. It is left as it is.").format(
                    path=OLD_UDEV_RULE_PATH))
        elif old_rule == "unknown":
            lines.append(_(
                "Understeer can't check what {path} is. It is left as it "
                "is.").format(path=OLD_UDEV_RULE_PATH))
        self.perm_row.set_subtitle("\n\n".join(lines))
        # Joining "games" is all that is offered, and only by a click
        self.perm_btn.set_visible(kind == "join")

    def _fix_permissions(self):
        mode = self._permission_mode()
        if mode and mode[0] == "join":
            self._join_group()

    def _join_group(self):
        if not join_group():
            self._notify(_("Setting up permissions failed"))
            return
        self._update_banner()     # keeps pending changes, unlike a reload
        self._notify(_(
            "Added to “{group}”. Log out and back in to tune live.").format(
                group=GAMES_GROUP))

    def _on_banner_button(self):
        if self.device_path:
            self._fix_permissions()
        else:
            self._detect_device()

    def _detect_device(self):
        """Look for the wheelbase again, e.g. after it was switched on."""
        before = self.device_path
        self.device_path = find_device_path()
        self.rumble_path = find_rumble_path()
        self.writable = bool(self.device_path) and can_write(self.device_path)
        self._observe_state()       # gone, come or another one: seen first
        if before is not None or self.device_path is not None:
            # Only called when there was none, or its folder is gone: seen
            # to go, come or change, also as the same path again. Before
            # the values (and slot) of the one found are read.
            self.tuning_mode.attach(None)
            self._mode_needs_read = False
            self._device_changed()
        self._refresh_device_state()
        self._library_device_changed()
        self._start_inputs()
        if self.device_path:
            GLib.timeout_add(INPUT_SETTLE_MS, lambda: self._start_inputs() and False)

    def _check_plugged(self):
        """Notice a wheelbase being switched on, off or plugged in again.

        Plugging in again gives the device folder a new name, so a gone
        folder means: look again. A new device counts only once the driver
        has made its settings (FF), and udev has given write access to them,
        which can take a moment longer; without it after ACCESS_LOOKS looks,
        it counts all the same. A game started meanwhile finds none yet: its
        preset is offered once the wheelbase counts, not lost.
        """
        self._plug_tick = (getattr(self, "_plug_tick", 0) + 1) % PLUG_TICKS
        if self._plug_tick:
            return False
        if self.device_path and os.path.isdir(self.device_path):
            return False
        found = find_device_path()
        if self.device_path is None and (
                found is None or not os.path.exists(os.path.join(found, "FF"))):
            self._access_looks = 0
            return False
        if (self.device_path is None and not can_write(found)
                and self._access_looks < ACCESS_LOOKS):
            self._access_looks += 1
            self._plug_tick = -1            # look again the next time
            return False
        self._access_looks = 0
        if found is None:
            log.info("Wheelbase %s is gone", self.device_path)
        else:
            log.info("Wheelbase found: %s", found)
        had_device = self.device_path is not None
        self._detect_device()
        if self.device_path:
            # Only read anew (_detect_device()): no preset is applied for a
            # game already running, that happens only when a game starts.
            # One chosen without a wheelbase is only offered: writing it can
            # change the force while the wheel is held
            if self._preset_not_written() and not self._tuning_edits_blocked():
                self._notify_not_written()
                self._offer_apply()         # on the desktop, in the background
            else:
                self._notify(_("Wheelbase connected"))
        elif had_device:
            self._notify(_("Wheelbase disconnected"))
        return True

    def _follow_access(self):
        """Write access can come or go while the wheelbase stays, e.g. given
        by udev only after it was found: follow it. Not while changes wait:
        they stay the user's to apply or discard. Nothing is written or
        read for it."""
        if self.pending or self._live_timer:
            return
        writable = can_write(self.device_path)
        if (writable == self.writable
                # Being unplugged: _check_plugged() follows that
                or not os.path.exists(os.path.join(self.device_path, "FF"))):
            return
        self.writable = writable
        log.info("Write access has changed: %s", describe_access(self.device_path))
        self._update_banner()

    def _attr_file(self, attr_id):
        return os.path.join(self.device_path, attr_id)

    def _reload_from_device(self):
        """Read again on request, first refreshing the mode of this device."""
        guard = self._guard()
        if guard is not None and guard.busy:
            # Only the switch follower reads anew, also with no device path.
            if (self.pending or self._live_timer or self._values_expected is not None
                    or self._pending_preset is not None):
                status = self.status_label.get_label()
                self._cancel_pending()
                self._set_status(status)
            return
        if self.device_path:
            self._observe_state()
            if self._follow_interface() or self._check_tuning_mode():
                return
        self._load_from_device()

    def _load_from_device(self, *, change=None, sample=None):
        """Read every setting from the device, each strictly (_read_state()),
        and tell what is known of it (_set_value_state()): OBSERVED with
        the value read, shown on its tile and made its undo baseline if
        the tile shows it as it is (else no baseline); NOT_PROVIDED only for
        a file that isn't there in a folder seen unchanged before and after
        reading it, with the slot read as ready; else UNOBSERVED with why.
        Every value is UNOBSERVED while the slot isn't read as ready (the
        driver may show placeholders then, E4). A value not observed has no
        baseline: what its tile showed before is no undo target."""
        self._cancel_pending()
        if not self.device_path:
            if change is not None:
                return REFUSED_FOLDER
            self._read_context = None
            self._preset_baselines.clear()
            self.device_values = {}
            self.value_states = {}
            self._shown_otherwise.clear()
            self._show_not_taken()
            for row in self.rows.values():
                row.set_supported(True)
                row.set_baseline(row.get())
            self._set_status(_("No device"))
            self._update_mode_switch()
            return
        guard = self._guard()
        held = guard is not None and guard.busy
        mode = self.tuning_mode
        read_only = mode.path is None and mode.identity is not None
        if (not held and not read_only and self.tuning_mode.current is None
                and self._context_blocked()):
            self._slot_unsure = True
            self._read_context = None
            self._update_mode_switch()
            return
        if held and change is None:
            self._update_mode_switch()
            return
        self.answers.look(self.device_path)
        before = sample_tuning(self.device_path, mode_optional=read_only)
        if guard is not None:
            guard.record_sample(self.device_path, before)
        if change is not None and before != sample:
            return REFUSED_GENERATION
        reads = {attr_id: self._read_state(attr_id) for attr_id in self.rows}
        after = sample_tuning(self.device_path, mode_optional=read_only)
        if guard is not None:
            guard.record_sample(self.device_path, after)
        if before != after:
            after = None
        current_identity = tuning_identity(self.device_path)
        bound = current_identity is not None and current_identity == mode.identity
        context_ready = (bound and after is not None and after[1] == current_identity
                         and after[3] is mode.current)
        slot_not_ready = bound and after is None and self._read_slot() is None
        if change is not None:
            if not context_ready:
                return REFUSED_GENERATION
            why = guard.release(change, folder=self.device_path, sample=after)
            if why:
                return why
        old_context = self._read_context
        self.device_values = {}
        self.value_states = {}
        self._shown_otherwise.clear()
        if not bound:
            mode.attach(None)
            self._mode_needs_read = True
            self._device_changed()
        slot = after[2] if context_ready else None
        self.device_values["SLOT"] = slot
        self._mode_needs_read = not context_ready
        # A valid state: Auto is one, in either menu. Only its values are
        # never written (_values_read_only()), so no Undo baseline is taken
        # from them: there is nothing to go back to.
        valid = context_ready and (read_only or slot in observable_slots(
            mode.current, self.slot_count))
        baselines = valid and slot != AUTO
        self._read_context = self._value_read_context() if context_ready else None
        if self._read_context != old_context:
            self._cancel_preset_check()
            self._preset_baselines.clear()
            now = self._read_context
            if old_context is not None and (now is None or now[:2] != old_context[:2]
                    or now[3] != old_context[3] or now[5] != old_context[5]
                    or now[4] != old_context[4] + 1 or now[2] == old_context[2]):
                self._preset_mode_unknown()
        protect = (old_context is not None and old_context == self._read_context
                   and self._read_context == self._preset_write_context)
        if not protect:
            self._preset_write_ids.clear()
        for attr_id, row in self.rows.items():
            state, value, error = reads[attr_id]
            if slot_not_ready:
                self._set_value_state(attr_id, UNOBSERVED, DRIVER_NOT_READY)
            elif not context_ready:
                cause = MISSING_UNCONFIRMED if state == VALUE_MISSING else CONTEXT_UNCONFIRMED
                self._set_value_state(attr_id, UNOBSERVED, cause)
            elif state == VALUE_READY:
                self._set_value_state(attr_id, OBSERVED, value=value)
            elif state == VALUE_MISSING:
                self._set_value_state(attr_id, NOT_PROVIDED)
            else:
                self._set_value_state(attr_id, UNOBSERVED,
                                      self._cause_of(state, error))
            exact = (self.value_states[attr_id][0] == OBSERVED
                     and self._show_observed(attr_id, value))
            if (attr_id in self._preset_baselines
                    and (not exact or self._preset_baselines[attr_id] != value)):
                self._invalidate_preset_baseline(attr_id)
            elif not protect or attr_id not in self._preset_write_ids:
                row.set_baseline(value if exact and baselines else None)
        log.info("Read from wheelbase (slot %s): %s",
                 self.device_values["SLOT"] or "auto"
                 if self.device_values["SLOT"] is not None else None,
                 " ".join(f"{a}={v}" for a, v in self.device_values.items()
                          if a != "SLOT" and v is not None))
        missing = [f"{a} ({cause})" for a, (state, cause) in self.value_states.items()
                   if state == UNOBSERVED]
        if missing:
            log.info("Could not read from the driver: %s", ", ".join(missing))
        absent = [a for a, (state, _c) in self.value_states.items()
                  if state == NOT_PROVIDED]
        if absent:
            log.info("Not provided by the driver: %s", ", ".join(absent))
        if self._interface_blocked():
            # Which slot this is isn't known for certain: no preset is kept
            # for it, or told as confirmed there
            self._preset_mode_unknown()
        elif valid:
            self._follow_slot(fresh=True)
        # A fresh slot and current mode are needed before the window can
        # use this context. A held switch still takes precedence (E9-b).
        self._slot_unsure = not valid or self._switch_held()
        self._set_driver_status()
        self._preset_unobserved(a for a, (state, _c) in self.value_states.items()
                                if state == UNOBSERVED)
        if valid:
            self._follow_reconnect()
        self._show_not_taken()
        self._update_preset_indicator()
        self._update_mode_switch()

    # -----------------------------------------------------------------------
    # Writing
    # -----------------------------------------------------------------------
    def _guard(self):
        """The app's TuningGuard, None without it and its SwitchFollow
        (nothing is written then)."""
        guard = self.tuning_guard
        return (guard if isinstance(guard, TuningGuard)
                and isinstance(self.tuning_switch, SwitchFollow) else None)

    def _observe_state(self):
        """Let the app's guard see the state of the wheelbase as it is now
        (TuningGuard.observe(), reading only): seen changed, everything
        acted on before is refused from then on (REFUSED_GENERATION), also
        once it is back as it was; seen unchanged, nothing. The guard and
        what it saw are the app's, shared by every window. Nothing without
        a guard (nothing is written then anyway)."""
        guard = self._guard()
        if guard is not None:
            guard.observe(self.device_path)

    def _switch_held(self):
        """Whether the guard holds a slot or menu switch not let go; also
        True without a guard: nothing is known for certain then."""
        guard = self._guard()
        return guard is None or guard.busy

    def _expect_values(self):
        """(TuningExpectation, None) for the wheelbase as it is now, or
        (None, why not): to be called when the user acts, never right
        before writing (device.expect_tuning())."""
        guard = self._guard()
        if guard is None:
            return None, NO_GUARD
        if not self.device_path:
            return None, REFUSED_FOLDER
        expected, why = expect_tuning(guard, self.device_path, self.slot_count)
        if why is None and (not self._still_bound()
                or (expected.slot, expected.advanced)
                != (self.device_values.get("SLOT"), self.tuning_mode.current)):
            return None, REFUSED_GENERATION
        return expected, why

    def _capture_values(self):
        """What an action the user starts now writes later is bound to (a
        preset chosen, also in the tray, after a dialog; a game started):
        (expected, None), or (None, why not); (None, None) without a
        wheelbase. With values pending, the expectation they are bound to:
        written together, they are bound to the same."""
        if not self.device_path:
            return None, REFUSED_BUSY if self._tuning_edits_blocked() else None
        if self.pending:
            if self._values_expected is None:
                return None, NO_EXPECTATION
            return self._values_expected, None
        return self._expect_values()

    def _bind_values(self, attrs, expected=None):
        """Before values of attrs (ids) are queued: None if they may be,
        else why not. Without values pending they are bound to expected
        (made when the user acted) or else to the wheelbase as it is now;
        with values pending only to what those are bound to (expected must
        be that, if given): never mixed with values of another state. Each
        time it is checked as for writing (device.check_tuning(); the
        permit is dropped): nothing is queued while writing is refused,
        e.g. while a failed write may linger (REFUSED_LOCKED)."""
        guard = self._guard()
        if guard is None:
            return NO_GUARD
        if self.pending:
            batch = self._values_expected
            if batch is None:
                return NO_EXPECTATION
            if expected is not None and expected is not batch:
                return OTHER_BATCH
            expected = batch
        elif expected is None:
            expected, why = self._expect_values()
            if why:
                return why
        attrs = frozenset(a for a in attrs if a in self.rows)
        if attrs:
            _permit, why = check_tuning(guard, expected, OP_VALUES, attrs)
            if why:
                return why
        if not self.pending:
            self._values_expected = expected
        self._last_value_refusal = None
        return None

    def _values_refused(self, why, ids=()):
        """Values not queued for why: the tiles of ids not pending show
        what the wheelbase is known to have again, and it is told."""
        for attr_id in ids:
            row = self.rows.get(attr_id)
            value = self.device_values.get(attr_id)
            if row is not None and value is not None and attr_id not in self.pending:
                self._show_observed(attr_id, value)
        if self._tuning_edits_blocked():
            return
        guard = self._guard()
        refusal = (why, self._read_context, None if guard is None else guard.observed)
        if self._last_value_refusal == refusal:
            return
        self._last_value_refusal = refusal
        log.warning("Shown to the user: not queued (%s): %s", why,
                    ", ".join(ids) or "-")
        self._set_status(_("Not written"))
        self._update_tuning_status()
        self._notify(refusal_text(why))
        self._update_preset_indicator()

    def _on_setting_changed(self, row):
        if self._tuning_edits_blocked() or self.rows.get(row.setting["id"]) is not row:
            return
        # Set by the user: no stand-in for a value read any more
        self._shown_otherwise.discard(row.setting["id"])
        self._update_preset_indicator()
        if not self.device_path or not row.row.get_sensitive():
            return
        attr_id = row.setting["id"]
        why = self._bind_values({attr_id})
        if why:
            self._values_refused(why, (attr_id,))
            return
        self._queue(attr_id, row.get())
        if self.writable:
            if not row.held:
                self._set_status(_("Writing…"))
            if self._live_timer:
                GLib.source_remove(self._live_timer)
            self._live_timer = GLib.timeout_add(LIVE_DELAY_MS, self._live_due)
        else:
            self._update_pending_bar()

    def _queue(self, attr_id, value):
        """A value to write. Without write access (writable False), one
        the wheelbase has already is left out, so that nothing is written
        for it, e.g. after Discard or for a preset it matches."""
        self._pending_preset_touched(attr_id)   # tells nothing, decides nothing
        self._invalidate_check_for_edit(attr_id)
        self._slot_touched(attr_id)             # neither does this (E9-b)
        if self.writable or value != self.device_values.get(attr_id):
            self.pending[attr_id] = value
        else:
            self.pending.pop(attr_id, None)
        self._update_undo()

    def _live_due(self):
        """The short delay of a live change is over: written now, but not
        while its slider is still held. Until then it counts as waiting, so
        nothing read from the wheelbase moves the slider meanwhile."""
        if any(row.held for a, row in self.rows.items() if a in self.pending):
            return GLib.SOURCE_CONTINUE
        return self._flush_live()

    def _flush_live(self):
        self._live_timer = 0
        self._flush_pending()
        return GLib.SOURCE_REMOVE

    def _apply_pending_from_ui(self):
        if not self._tuning_edits_blocked():
            self._flush_pending(preset=True)

    def _write_values(self, expected, values):
        """Write values {id: value} under one permit for expected, in
        order, each once, and return the TuningWriteResult: the first
        failure or refusal ends it, nothing is tried again. Refused as a
        whole without the app's guard or an expectation, or if the
        wheelbase isn't as expected any more (device.check_tuning())."""
        guard = self._guard()
        why = (NO_GUARD if guard is None
               else NO_EXPECTATION if expected is None else None)
        if why is None:
            try:
                values = {a: int(v) for a, v in values.items()}
            except (TypeError, ValueError):
                why = REFUSED_VALUE
        if why is None:
            permit, why = check_tuning(guard, expected, OP_VALUES, values)
        if why:
            log.warning("Not written (%s): %s", why, ", ".join(values))
            return TuningWriteResult(refused=tuple((a, why) for a in values))
        return write_tuning(permit, values, self.answers)

    def _write_pending(self):
        """Write the pending changes in one go, under the expectation they
        are bound to, and read them back into device_values; returns what
        was written (Written), None if nothing was pending. Tells nothing:
        that is left to the caller. Pending and their expectation are gone
        afterwards, whatever came of it: nothing is resumed."""
        if not self.pending:
            return None
        written = list(self.pending)
        paths = {a: self._attr_file(a) for a in self.pending}
        values = dict(self.pending)
        writes = {paths[a]: v for a, v in values.items()}
        expected, self._values_expected = self._values_expected, None
        self.pending = {}
        handed = dict(writes)
        result = self._write_values(expected, values)
        # What the device holds now; it may round, e.g. vibration to tens.
        # It never makes a write that failed or wasn't tried a written one.
        readback = {}
        unobserved = []
        for attr_id in written:
            observed = self.value_states.get(attr_id, (None, None))[0]
            readback[attr_id] = self._read_back(attr_id,
                                                attr_id in result.written)
            if readback[attr_id] is None and observed != UNOBSERVED:
                unobserved.append(attr_id)
            info = self._confirmed_here
            if (info is not None and attr_id in info.read
                    and (attr_id not in result.written or readback[attr_id] != info.read[attr_id])):
                self._slot_touched(attr_id)
        self._preset_unobserved(unobserved)
        self._show_not_taken()
        self._update_undo()
        self._update_tuning_status()    # e.g. writes held back after a failure
        ok = tuple(a for a in written if a in result.written)
        not_written = tuple(a for a in written if a not in ok)
        return Written(
            paths=MappingProxyType(paths), writes=MappingProxyType(handed),
            failed=tuple(paths[a] for a in not_written),
            failed_ids=not_written, ok=ok,
            readback=MappingProxyType(readback),
            errors=tuple(result.failed), refused=tuple(result.refused),
            not_tried=tuple(result.not_tried),
            attempted=tuple(result.attempted),
            not_taken=MappingProxyType({
                a: taken for a, taken in self._not_taken().items()
                if a in ok and taken[0] == values[a]}))

    def _read_back(self, attr_id, written):
        """Read attr_id again after its write (written: the driver took it,
        TuningWriteResult.written) and tell what is known of it now
        (_set_value_state()); returns the value read, None if none. D1: a
        value the driver took that can't be read back because reading
        failed with EIO (a passing read error) stays usable, as not read
        back, so that a later regular write can read it again; any other
        failure (ENODEV, ENOENT, EACCES, EPERM, ...), an invalid value or a
        value not taken (failed, refused, not tried) can't be used until
        it is read again. Nothing is written."""
        state, value, error = self._read_state(attr_id)
        if state == VALUE_READY:
            self._set_value_state(attr_id, OBSERVED, value=value)
            return value
        if written and state == VALUE_UNREADABLE and error == errno.EIO:
            self._set_value_state(attr_id, UNOBSERVED, NOT_READ_BACK)
        else:
            self._set_value_state(attr_id, UNOBSERVED,
                                  self._cause_of(state, error))
        return None

    def _flush_pending(self, preset=False, written=None, *, refresh_d1_status=True):
        """Write the pending changes; returns the names that failed.
        written: a list the Written of it is put into, if any was pending.

        preset: Apply chosen by the user. If what is written is still the
        preset waiting for it as placed, what became of that preset is told
        (_finish_pending_preset()) instead of the usual messages; the write
        is the same. Written any other way (switching slots, live, several
        values at once) no preset waits any more, and nothing of it is told."""
        if self._tuning_edits_blocked():
            self._cancel_pending()
            return []
        ctx = self._take_pending_preset() if preset else None
        self._pending_preset = None     # whatever is written now, it isn't one
        result = self._write_pending()
        if result is None:
            return []
        if written is not None:
            written.append(result)
        failed = result.failed
        self._update_pending_bar()
        if ctx is not None:
            self._finish_pending_preset(ctx, result)    # also tells failures
            return [os.path.basename(p) for p in failed]
        _shown, unshown = self._show_read_back(result.readback, result.paths)
        self._update_preset_indicator()
        parts = self._value_readback_notes(result)
        if unshown:
            parts.append(_("Readback values cannot be shown: {values}").format(
                values=", ".join(f"{a}={v}" for a, v in unshown.items())))
        if failed:
            return self._report_written(result, readback_notes=parts)
        if parts:
            self._set_status("; ".join(parts))
            if refresh_d1_status and len(parts) == 1 and not unshown:
                unread = [a for a in result.ok if result.readback.get(a) is None]
                if unread and all(self.value_states[a] == (UNOBSERVED, NOT_READ_BACK)
                                  for a in unread):
                    # Hand a D1-only write notice back to the driver status
                    # on the next regular read in the same context.
                    self._d1_status_context = self._read_context
        return []

    @staticmethod
    def _value_readback_notes(result):
        """Report differences and missing readings for accepted writes."""
        unread = [a for a in result.ok if result.readback.get(a) is None]
        otherwise = [a for a in result.ok if a not in unread
                     and a not in result.not_taken and result.readback.get(a) != result.writes.get(result.paths[a])]
        parts = []
        if result.not_taken:
            parts.append(_("Not taken by the wheelbase: {names}").format(
                names=not_taken_names(result.not_taken)))
        if otherwise:
            parts.append(_("Written, read back otherwise: {names}").format(
                names=", ".join(otherwise)))
        if unread:
            parts.append(_("Written, not read back: {names}").format(
                names=", ".join(unread)))
        return parts

    def _report_written(self, result, message=None, *, readback_notes=()):
        """Tell the writes of result (Written) not done: in the status line
        and in a message offering a report; message: its text instead of
        the usual one. Refused without a write failing: why (the first
        reason) is told instead, also after message. Else, without
        message: what was written before (it stays written, nothing is
        taken back), what failed and what wasn't tried after it. A write
        that failed from write() on holds value writes back (H1): that is
        told with it (failed_write_attempted()), not for one that failed
        before write().
        readback_notes describes additional observations from this batch.
        Returns the names not written."""
        details = (_("Details: {details}.").format(details="; ".join(readback_notes))
                   if readback_notes else "")
        names = ", ".join(os.path.basename(p) for p in result.failed)
        done = ", ".join(result.ok)
        if result.refused and not result.errors:
            why = result.refused[0][1]
            self._set_status(_("Not written: {names}").format(names=names))
            log.warning("Shown to the user: not written (%s): %s; written "
                        "before: %s", why, names, done or "none")
            text = refusal_text(why)
            if message:
                text = f"{message} {text}"
            elif done:
                written = _("Written: {names}.").format(names=done)
                text = f"{written} {text}"
            if not message and result.not_tried:
                skipped = _("Not tried after that: {names}.").format(
                    names=", ".join(result.not_tried))
                text = f"{text} {skipped}"
            self._notify_report(f"{text} {details}" if details else text)
            return [os.path.basename(p) for p in result.failed]
        self._set_status(_("Write failed: {names}").format(names=names))
        log.warning("Shown to the user: could not write %s (failed: %s; not "
                    "tried after it: %s; written before: %s)", names,
                    ", ".join(f"{a} {e}" for a, e in result.errors) or "-",
                    ", ".join(result.not_tried) or "-", done or "none")
        if not message:
            parts = []
            if done:
                parts.append(_("Written: {names}.").format(names=done))
            failed = ", ".join(a for a, _error in result.errors) or names
            parts.append(_("Could not write: {names}.").format(names=failed))
            if result.not_tried:
                parts.append(_("Not tried after that: {names}.").format(
                    names=", ".join(result.not_tried)))
            message = " ".join(parts)
        if details:
            message = f"{message} {details}"
        if failed_write_attempted(result):
            message = f"{message} {failed_write_note()}"
        self._notify_report(message)
        return [os.path.basename(p) for p in result.failed]

    def _notify_report(self, message):
        """A message with a button to report it."""
        self._notify(message, _("Report…"),
                     lambda: ReportDialog(self, title=message))

    def _cancel_pending(self):
        if self._live_timer:
            GLib.source_remove(self._live_timer)
            self._live_timer = 0
        self.pending = {}
        self._values_expected = None    # gone with them, never resumed
        self._update_pending_bar()

    def _update_pending_bar(self):
        n = len(self.pending)
        waiting = n > 0 and not self.writable
        self._update_undo()
        self.pending_bar.set_revealed(waiting)
        self.pending_label.set_label(_("Pending changes: {n}").format(n=n))
        if waiting:
            self._set_status(_("Changes not applied yet"))
        elif self.device_path and not self._live_timer:
            self._set_driver_status()
        if not self.pending:
            # Written, discarded, read again or taken back by hand: a preset
            # that waited for Apply doesn't wait any more
            self._pending_preset_gone()

    def _set_driver_status(self):
        """Summarize the observations already available to the window: in
        sync only with the slot known and every setting either read as a
        valid value or not provided by the driver (a value not read
        reliably, also one not read back, isn't), and every value read
        shown on its tile as it is."""
        slot = self.device_values.get("SLOT")
        if self._interface_blocked():
            self._set_status(_("Tuning changes are locked"))
        elif self.tuning_mode.current is None and self._tuning_edits_blocked():
            self._set_status(_("The tuning menu mode could not be read reliably."))
        elif (self._slot_unsure or slot is None or slot > self.slot_count
                or (self.tuning_mode.current is False and slot not in STANDARD_SLOTS)
                or any(self.value_states.get(a, (None, None))[0]
                       not in (OBSERVED, NOT_PROVIDED)
                       or self.value_states[a][0] == OBSERVED
                       and self.device_values.get(a) is None
                       for a in self.rows)):
            self._set_status(_("Some tuning values or the slot could not be "
                               "read reliably"))
        elif self._shown_otherwise:
            self._set_status(_("Some values of the wheelbase can't be shown here"))
        else:
            self._set_status(_("In sync with the driver"))

    def _set_status(self, text):
        self._d1_status_context = None   # a newer status replaces the write notice
        self.window_title.set_subtitle(text)
        self.window_title.set_tooltip_text(text)
        self.status_label.set_label(text)
        self.status_label.set_tooltip_text(text)    # whole, where cut

    def _place_values(self, values):
        """Show values on their tiles, without on_change, and with a
        wheelbase queue them (_queue()); writes nothing. Returns what was
        done (Placed)."""
        before = dict(self.pending)
        skipped, shown, queued, left_out = {}, {}, {}, []
        for attr_id, value in values.items():
            row = self.rows.get(attr_id)
            if row is None or not row.row.get_sensitive():
                skipped[attr_id] = ("no control" if row is None
                                    else "not read" if row.state == UNOBSERVED
                                    else "not provided")
                continue
            row.set(value)
            self._shown_otherwise.discard(attr_id)  # what is asked for now
            shown[attr_id] = row.get()
            if self.device_path:
                self._queue(attr_id, shown[attr_id])
                # _queue() puts the value into pending or takes it out
                if attr_id in self.pending:
                    queued[attr_id] = self.pending[attr_id]
                else:
                    left_out.append(attr_id)
        return Placed(
            requested=MappingProxyType(dict(values)),
            skipped=MappingProxyType(skipped), shown=MappingProxyType(shown),
            queued=MappingProxyType(queued), left_out=tuple(left_out),
            pending_before=MappingProxyType(before),
            pending_after=MappingProxyType(dict(self.pending)))

    def _set_setting(self, attr_id, value):
        if self._tuning_edits_blocked():
            return
        row = self.rows.get(attr_id)
        if row and row.get() != value:
            row.set(value, silent=False)

    def _apply_values(self, values, action=None):
        """Set several settings and report what happened when an action is named.

        Return the outcome and the IDs that failed or were refused.
        The writes are bound when the user acts or to the existing pending batch.
        """
        if self._tuning_edits_blocked():
            return "refused", list(values)
        if self.device_path:
            why = self._bind_values(values)
            if why:
                self._values_refused(why)
                return "refused", list(values)
        placed = self._place_values(values)
        written = []
        failed = []
        if self.device_path and self.writable:
            failed = self._flush_pending(written=written)
        elif self.device_path:
            self._update_pending_bar()
        if not written:
            self._update_preset_indicator()
        if failed:
            return "failed", failed     # _flush_pending told the batch result

        if not placed.shown:
            outcome, message = "skipped", _("No applicable settings.")
        elif not self.device_path:
            outcome = "no device"
            message = _("Changes shown locally. No device is connected.")
        elif placed.queued and self.pending:
            outcome, message = "pending", _("Changes not applied yet")
        elif not placed.queued:
            outcome = "unchanged"
            message = _("Values match the last readings from the driver.")
        else:
            notes = self._value_readback_notes(written[0])
            if notes:
                outcome, message = "unconfirmed", "; ".join(notes)
            else:
                outcome = "written"
                message = _("The driver accepted the changes and readback matched.")
        if action:
            if placed.skipped:
                message = " ".join((message, _("Skipped settings: {names}.").format(
                    names=", ".join(placed.skipped))))
            self._notify(_("{action} — {result}").format(action=action, result=message))
        return outcome, []

    def _undo_available(self):
        """Whether Undo All has something to do now: a change waiting to be
        written (discarded by it), or a tile that can be used and differs
        from its undo baseline; never while values may not be changed."""
        return not self._tuning_edits_blocked() and (bool(self.pending) or any(
            r.baseline is not None and r.row.get_sensitive()
            and r.get() != r.baseline for r in self.rows.values()))

    def _update_undo(self):
        available = self._undo_available()
        self.undo_btn.set_sensitive(available)
        self.undo_action.set_enabled(available)

    def _undo_all(self):
        """Every tile that can be used back to its undo baseline, as
        _apply_values() does (written through the guard as any value);
        tiles that can't be used, or without a baseline, are left out."""
        if self._tuning_edits_blocked():
            return
        self._cancel_pending()
        changed = {a: r.baseline for a, r in self.rows.items()
                   if r.baseline is not None and r.row.get_sensitive()
                   and r.get() != r.baseline}
        if changed:
            self._apply_values(changed, _("Undo All"))

    def _notify(self, text, button=None, action=None):
        """Show a message right away.

        Adw.Toast messages queue up, so changing something quickly (slots,
        presets, ...) would show each message for its full time, one after
        another, and the latest one far too late. Instead there is only one
        message: the next one takes over its text and its time starts again.
        An optional button (e.g. Undo) calls action().

        While the preferences are open, messages show there instead.
        """
        if self._prefs_open():
            # The preferences queue their messages too: the next one
            # replaces the one shown.
            if self._prefs_toast is not None:
                self._prefs_toast.dismiss()
            toast = Adw.Toast(
                timeout=(TOAST_BUTTON_MS if button else toast_ms(text)) // 1000,
                custom_title=self._toast_label(text))
            if button:
                toast.set_button_label(button)
                toast.connect("button-clicked", lambda t: action())
            toast.connect("dismissed", lambda t: setattr(
                self, "_prefs_toast", None) if self._prefs_toast is t else None)
            self._prefs_toast = toast
            self.prefs.add_toast(toast)
            return
        if self._toast is None:
            toast = Adw.Toast.new("")
            toast.set_use_markup(False)     # names are plain text
            toast.set_timeout(0)            # hidden by our own timer
            toast.connect("dismissed", self._on_toast_dismissed)
            toast.connect("button-clicked", self._on_toast_button)
            self._toast_text = self._toast_label("")
            toast.set_custom_title(self._toast_text)
            self._toast = toast
            self.toasts.add_toast(toast)
        self._toast_text.set_label(text)
        self._toast_text.set_width_chars(min(len(text), TOAST_MIN_CHARS))
        self._toast.set_button_label(button)
        self._toast_action = action if button else None
        if self._toast_timer:
            GLib.source_remove(self._toast_timer)
        self._toast_timer = GLib.timeout_add(
            TOAST_BUTTON_MS if button else toast_ms(text), self._hide_toast)

    @staticmethod
    def _toast_label(text):
        """The text of a message: one line up to TOAST_CHARS characters,
        longer ones wrap (also a long name, so it can't make the message
        wider than the window), read whole up to TOAST_LINES lines."""
        label = name_label(Gtk.Label(label=text, justify=Gtk.Justification.CENTER),
                           lines=TOAST_LINES, chars=TOAST_CHARS)
        label.set_width_chars(min(len(text), TOAST_MIN_CHARS))
        return label

    def _hide_toast(self):
        self._toast_timer = 0
        if self._toast is not None:
            self._toast.dismiss()
        return GLib.SOURCE_REMOVE

    def _on_toast_button(self, toast):
        if toast is self._toast and self._toast_action:
            self._toast_action()

    def _drop_message_actions(self):
        """The messages shown keep their text, without their buttons: what
        those did belongs to what was shown before (e.g. the Undo of a
        Games page made again)."""
        self._toast_action = None
        if self._toast is not None:
            self._toast.set_button_label(None)
        if self._prefs_toast is not None:
            self._prefs_toast.set_button_label(None)

    def _on_toast_dismissed(self, toast):
        if self._toast is toast:
            self._toast = None
            self._toast_action = None
            if self._toast_timer:               # closed by the user
                GLib.source_remove(self._toast_timer)
                self._toast_timer = 0

    def _check_device(self):
        """Follow changes made on the wheelbase itself.

        Switching the slot there reloads everything; a value changed in its
        tuning menu moves the matching control. Values the app wrote itself
        are already in device_values, so they don't count as changes.
        """
        # First of all: a state seen changed (slot, menu, gone, another
        # wheelbase, not readable) makes everything acted on before stale,
        # before anything else follows it
        self._observe_state()
        if self._check_plugged():
            return GLib.SOURCE_CONTINUE
        if self._follow_interface():
            return GLib.SOURCE_CONTINUE
        self._caps_tick = (getattr(self, "_caps_tick", 0) + 1) % CAPS_TICKS
        if not self._caps_tick:
            self._check_capabilities(follow_mode=False)
        if self._follow_switch():
            # A switch held: only it is followed, by reading (also without
            # a wheelbase, e.g. one plugged in again under another name)
            return GLib.SOURCE_CONTINUE
        if not self.device_path:
            return GLib.SOURCE_CONTINUE
        self._follow_access()
        self.answers.look(self.device_path)
        self.answers.save()
        self._show_not_taken()
        self._check_wheel()
        if self._check_tuning_mode():
            return GLib.SOURCE_CONTINUE     # the values were read again
        if self.tuning_mode.current is None and self.tuning_mode.path is not None:
            return GLib.SOURCE_CONTINUE
        self._check_confirmed_preset_file()
        slot = self._read_slot()
        previous_slot = self.device_values.get("SLOT")
        if slot is None and not self._slot_unsure:
            self._slot_unsure = self._mode_needs_read = True
            self._read_context = None
            self._cancel_pending()
            self._preset_mode_unknown()
            self._update_mode_switch()
        if self._live_timer and self._still_bound():
            return GLib.SOURCE_CONTINUE
        if slot is not None and (slot != previous_slot or self._mode_needs_read
                                or not self._still_bound()):
            discarded = bool(self.pending)
            self._load_from_device()
            current_slot = self.device_values.get("SLOT")
            if current_slot is not None and current_slot != previous_slot:
                self._tell_slot_changed(previous_slot, current_slot, discarded)
            return GLib.SOURCE_CONTINUE
        if self.pending:            # don't overwrite changes waiting for Apply
            return GLib.SOURCE_CONTINUE
        self._follow_values(slot)
        return GLib.SOURCE_CONTINUE

    def _tell_slot_changed(self, previous, slot, discarded=False):
        log.info("Slot changed on the wheelbase: %s -> %s%s", previous, slot,
                 ", unapplied changes discarded" if discarded else "")
        if self._interface_blocked():
            return      # which slot it is isn't known for certain
        name = short(self._slot_label(slot))
        text = (_("Slot changed on the wheelbase: {name}. Unapplied changes were discarded.")
                if discarded else _("Slot changed on the wheelbase: {name}"))
        self._notify(text.format(name=name))

    def _follow_values(self, slot):
        """Read every setting again (no Apply waiting, no live write) with
        slot the slot read just now, the same as read before or None: a
        value changed on the wheelbase moves its tile; what is known of a
        value follows what is read, one by one. A value read before that
        can't be read reliably any more (also while the slot isn't ready,
        E4) can't be used until read again, a value written and not read
        back (D1) only stays usable after a read error EIO in an unchanged
        state (_still_bound()). A value read again as valid (also one not
        provided before) is followed only in an unchanged state, else not
        until the next full read (fail closed). Never NOT_PROVIDED, no
        baseline set or brought back, nothing written."""
        bound = (slot is not None and slot == self.device_values.get("SLOT")
                 and self._still_bound())
        reads = None
        if self.tuning_mode.path is None:
            reads = {attr_id: self._read_state(attr_id) for attr_id in self.rows}
            if (self._read_slot() != slot
                    or tuning_identity(self.device_path) != self.tuning_mode.identity):
                return
        changed, moved, lost = False, False, []
        shown_otherwise = set(self._shown_otherwise)
        for attr_id, row in self.rows.items():
            state, value, error = (self._read_state(attr_id) if reads is None else reads[attr_id])
            old, cause = self.value_states.get(attr_id, (None, None))
            kept = old == UNOBSERVED and cause == NOT_READ_BACK     # D1
            if old is None:
                continue                # never read: left to a full read
            if slot is None:
                if old == OBSERVED or kept:
                    new = (UNOBSERVED, DRIVER_NOT_READY, None)
                else:
                    continue
            elif state == VALUE_READY:
                if old == OBSERVED:
                    if value == self.device_values.get(attr_id):
                        continue
                    log.info("Changed on the wheelbase: %s %s -> %s", attr_id,
                             self.device_values.get(attr_id), value)
                elif not bound:
                    continue            # not known to be the same state
                else:
                    log.info("Read from the driver again: %s %s", attr_id, value)
                new = (OBSERVED, None, value)
            elif old == NOT_PROVIDED and state == VALUE_MISSING:
                continue
            elif (kept and bound and state == VALUE_UNREADABLE
                  and error == errno.EIO):
                continue                # D1 stays (O-1)
            else:
                new = (UNOBSERVED, self._cause_of(state, error), None)
                if old == UNOBSERVED and not kept:
                    if cause != new[1]:
                        self._set_value_state(attr_id, *new[:2])
                    continue            # still not read reliably
            self._slot_touched(attr_id)
            self._invalidate_preset_baseline(attr_id)
            self._set_value_state(attr_id, new[0], new[1], new[2])
            if new[0] == OBSERVED:
                self._show_observed(attr_id, value)
            else:
                log.info("Could not read from the driver again: %s (%s)",
                         attr_id, new[1])
                if old == OBSERVED or kept:
                    lost.append(attr_id)
            changed = True
            moved = moved or (old, cause) != self.value_states[attr_id]
        refresh_status = bound and self._d1_status_context == self._read_context
        self._d1_status_context = None
        if refresh_status or moved or shown_otherwise != self._shown_otherwise:
            self._set_driver_status()
        self._preset_unobserved(lost)
        if changed:
            self._update_preset_indicator()

    # -----------------------------------------------------------------------
    # Wheelbase and steering wheel
    # -----------------------------------------------------------------------
    def _rim_name(self, rim_id):
        return RIMS.get(rim_id) or _("Unknown wheel (ID {id})").format(id=rim_id)

    def _wheel_text(self):
        """One line for the log and the report."""
        w = self.wheel
        parts = [f"base {w.get('base') or model_id(self.device_path)}"
                 f", firmware {w.get('base_firmware')}"]
        if w.get("rim_id"):
            parts.append(f"wheel {RIMS.get(w['rim_id'], 'unknown')} "
                         f"(id {w['rim_id']}), firmware {w.get('rim_firmware')}")
        return "; ".join(parts)

    def _check_capabilities(self, *, follow_mode=True):
        """Find out again which hardware functions there are and log a
        change, e.g. a wheel with other LEDs put on or pedals plugged in."""
        identity = tuning_identity(self.device_path)
        caps = capabilities.detect()
        self._mode_caps_identity = (identity if identity == tuning_identity(self.device_path)
                                    else None)
        if caps != self.capabilities:
            log.info("Hardware functions: %s", capabilities.summary(caps))
            self.capabilities = caps
            self._display_shown = None  # e.g. another wheelbase, or plugged in again
            if self.led_diagnostics is not None:
                self.led_diagnostics.hardware_changed()
        if follow_mode:
            self._check_tuning_mode()
        self._update_mode_switch()
        self._update_display_group()

    def _check_wheel(self):
        """Notice a steering wheel being put on or changed."""
        info = wheel_info(self.device_path)
        if info == self.wheel:
            return
        old_rim, self.wheel = self.wheel.get("rim_id"), info
        if info["rim_id"] != old_rim:
            log.info("Wheel: %s", self._wheel_text())
            if info["rim_id"] and old_rim:      # not when first reported
                self._notify(_("Steering wheel changed: {name}").format(
                    name=self._rim_name(info["rim_id"])))
        self._show_wheel_info()

    def _show_wheel_info(self):
        """Fill the Hardware rows in the preferences."""
        if not hasattr(self, "base_row"):
            return
        info = device_info.collect(self.device_path)

        def firmware(item):
            if item.known:
                return _("Firmware {version}").format(version=item.value)
            return _("Firmware: {state}").format(state=self._info_text(item))

        if not self.device_path:
            self.base_row.set_subtitle(_("Not connected"))
        else:
            self.base_row.set_subtitle(" · ".join((
                self._info_text(info["wheelbase"]),
                firmware(info["wheelbase_firmware"]))))
        rim = info["rim"]
        self.rim_row.set_visible(bool(self.device_path))
        self.rim_row.set_subtitle(
            self._info_text(rim) if not rim.known else " · ".join(
                (rim.value, firmware(info["rim_firmware"]))))
        for key, row in self.device_info_rows.items():
            row.set_subtitle(self._info_text(info[key]))

    @staticmethod
    def _info_text(item):
        """An item of device_info.collect() as shown: its value, or why
        there is none."""
        if item.known:
            return item.value
        state = {device_info.UNSUPPORTED: _("Not supported by the installed driver"),
                 device_info.UNAVAILABLE: _("Not available"),
                 device_info.UNKNOWN: _("Unknown")}[item.state]
        note = {device_info.NOT_CONNECTED: _("not connected"),
                device_info.NO_WHEEL: _("no steering wheel reported"),
                device_info.NOT_READABLE: _("could not be read"),
                device_info.NOT_LOADED: _("hid-fanatecff not loaded"),
                device_info.NOT_LISTED: _("not known to Understeer"),
                device_info.NOT_REPORTED: _("not reported by the driver"),
                device_info.INVALID: _("invalid value")}.get(item.note)
        details = [d for d in (item.value, note) if d]
        return f"{state} ({', '.join(details)})" if details else state

    def _copy_device_info(self):
        """Copy what is known about the hardware, read again now, as
        Markdown for a GitHub issue."""
        caps = capabilities.detect()
        text = device_info.report_text(device_info.collect(self.device_path),
                                       caps)
        Gdk.Display.get_default().get_clipboard().set(text)
        log.info("Device information copied")
        self._notify(_("Device information copied"))

    # -----------------------------------------------------------------------
    # Standard or Advanced tuning menu
    # -----------------------------------------------------------------------
    @staticmethod
    def _mode_text(advanced):
        """The mode for the log."""
        return {True: "Advanced", False: "Standard"}.get(advanced, "not readable")

    def _mode_feature(self):
        caps = self.capabilities
        if self.device_path and caps is not None and caps.tuning == self.device_path:
            feature = caps.get(capabilities.ADVANCED_MODE)
            if feature is not None and feature.paths == (self._attr_file("advanced_mode"),):
                return feature
        return None

    def _observe_tuning_mode(self):
        """Sample only the mode of the tuning folder this window follows."""
        mode = self.tuning_mode
        identity = tuning_identity(self.device_path)
        if identity is None:
            mode.attach(None)
            return None
        if identity != self._mode_caps_identity:
            self._check_capabilities(follow_mode=False)
        path = self._attr_file("advanced_mode")
        feature = self._mode_feature() if identity == self._mode_caps_identity else None
        same = (mode.path, mode.identity) == (path, identity)
        event = None
        if same:
            if feature is not None and not feature.readable:
                mode.current = None
            else:
                event = mode.poll()
        elif feature is not None:
            mode.attach(path, identity, readable=feature.readable)
        else:
            caps = self.capabilities
            if (identity != self._mode_caps_identity or caps.tuning != self.device_path
                    or caps.has(capabilities.ADVANCED_MODE)):
                mode.attach(None)
                return None
            try:
                os.lstat(path)
            except FileNotFoundError:
                path = None
            except OSError:
                pass  # absence could not be established
            mode.attach(path, identity, readable=False)
        if tuning_identity(self.device_path) != identity:
            mode.attach(None)
            return None
        return event

    def _context_blocked(self):
        """Whether the state of the wheelbase isn't known well enough to do
        anything with its settings: a switch held, the slot or tuning menu
        not read as valid (a state the menu has, Auto too), or not fresh.
        Reading is the window's; whether the values may be changed in a
        state that is known is _values_read_only()."""
        mode = self.tuning_mode
        guard = self._guard()
        slot = self.device_values.get("SLOT")
        return bool((guard is not None and guard.busy)
                    or self.device_path and (self._mode_needs_read
                    or mode.path is not None
                    and (mode.current is None or self._slot_unsure
                         or slot not in observable_slots(mode.current, self.slot_count))))

    def _values_read_only(self):
        """Whether the wheelbase is on Auto in a context that is known: its
        values are read and shown, never written (device.REFUSED_AUTO_READ_ONLY,
        which the guard refuses on its own too)."""
        return bool(self.device_path and not self._context_blocked()
                    and self.device_values.get("SLOT") == AUTO)

    def _tuning_edits_blocked(self):
        """Whether no value may be changed or written now, by any path (a
        tile, a quick value, Apply, Undo, Defaults, a preset in the window or
        the tray, a game): the context isn't known, it is Auto, or the
        driver's tuning interface isn't the one written to."""
        return (self._context_blocked() or self._values_read_only()
                or self._interface_blocked())

    def _values_locked(self):
        """Whether a failed value write holds value writes back here
        (device.TuningGuard.values_locked(); looks only)."""
        guard = self._guard()
        mode = self.tuning_mode
        return bool(guard is not None and self.device_path
                    and mode.current is not None and guard.values_locked(
                        mode.identity, self.device_values.get("SLOT"),
                        mode.current))

    def _mode_action_ready(self):
        # The wheelbase ignores another mode request during the settling time.
        feature = self._mode_feature()
        follow = self.tuning_switch
        return bool(feature and feature.writable
                    and self._mode_caps_identity == self.tuning_mode.identity
                    and self._tuning_context_ready()
                    and time.monotonic() >= follow.settle)

    def _refuse_held_switch(self, slot=None):
        if (self.device_path and not self._context_blocked()
                and self.tuning_mode.current is not None and self._guard() is None):
            self._switch_refused(NO_GUARD, slot)

    def _update_mode_switch(self):
        """Present the last observation and the independent editing limits."""
        mode = self.tuning_mode
        current = mode.current is not None
        self.mode_row.set_visible(mode.path is not None)
        self.standard_names_group.set_visible(mode.advanced is not None)
        text = self._mode_description
        if not current and mode.advanced is not None:
            text = _("The current tuning menu mode could not be read. "
                     "Last known mode: {mode}.").format(
                         mode=_("Advanced") if mode.advanced else _("Standard"))
        elif not current:
            text = _("The current tuning menu mode could not be read.")
        if text != self.mode_row.get_subtitle():
            self.mode_row.set_subtitle(text)
            self.mode_switch.update_property([Gtk.AccessibleProperty.DESCRIPTION], [text])
        editable = self._mode_action_ready()
        self.mode_row.set_sensitive(editable or not current)
        self.mode_switch.set_sensitive(editable)
        self.mode_switch.set_visible(mode.advanced is not None
                                     and (current or not self._mode_switching()))
        self._show_tuning_mode()
        self._update_slot_dropdown()        # the slots of the mode
        self._update_slot_switch()
        edits = not self._tuning_edits_blocked()
        for row in self.rows.values():
            row.set_tuning_editable(edits)
        self.apply_btn.set_sensitive(edits)
        self._update_undo()
        self.apply_preset_action.set_enabled(edits)
        self.apply_defaults_action.set_enabled(edits)
        self._update_tuning_status()
        app = self.get_application()
        if app is not None and hasattr(app, "tray"):
            app.tray.set_presets_enabled(edits)

    def _update_tuning_status(self):
        """The lasting reason why tuning changes are locked, shown below the
        live input; a driver with another tuning interface is told in the
        banner (_update_banner())."""
        guard = self._guard()
        held = guard is not None and guard.busy
        locked = self._interface_blocked()
        text = ""
        if self._values_read_only() and not locked:
            text = (_("Auto is selected. Its tuning values cannot be changed. "
                      "Choose another tuning slot to edit settings.")
                    if self.slot_dropdown.get_sensitive() else
                    _("Auto is selected. Its tuning values cannot be changed. "
                      "Choose another tuning slot on the wheelbase to edit settings."))
        elif held:
            text = _("Tuning changes are locked. Choose a tuning slot on the wheelbase if the switch does not finish.")
        elif locked:
            pass
        elif self.device_path and self._context_blocked():
            text = _("Tuning changes are locked until the slot and mode can be read reliably.")
        elif self._values_locked():
            text = failed_write_note()
        if self.tuning_status.get_label() != text:
            self.tuning_status.set_label(text)
            self.tuning_status.set_visible(bool(text))

    def _mode_switching(self):
        """Whether a switch of the tuning menu is written and not read
        back yet (ModeChange held by the guard, not done)."""
        guard = self._guard()
        change = guard.change if guard is not None else None
        return isinstance(change, ModeChange) and not change.done

    def _show_tuning_mode(self):
        """Show the mode the wheelbase is in, unless it is just switching."""
        mode = self.tuning_mode
        if mode.advanced is not None and not self._mode_switching():
            with self.mode_switch.handler_block(self._mode_handler):
                # Even setting the same active value stops GTK's click animation.
                if self.mode_switch.get_active() != mode.advanced:
                    self.mode_switch.set_active(mode.advanced)
                if self.mode_switch.get_state() != mode.advanced:
                    self.mode_switch.set_state(mode.advanced)

    def _on_mode_chosen(self, advanced):
        """Switched in the app: bound to the wheelbase as it is now, the
        menu is written once (ModeChange), then only read back for
        MODE_CONFIRM_SECONDS; never asked again, no slot chosen after it.
        Changes pending are written first, bound to what they were bound
        to; if not all of them are written and read back, the menu isn't
        switched. Returns True: the switch shows the mode as reached only
        once it is read back, and can't be used until the guard lets the
        switch go."""
        if not self._mode_action_ready():
            if advanced != self.tuning_mode.current:
                self._refuse_held_switch()
            self._show_tuning_mode()
            return True
        if advanced == self.tuning_mode.current:
            return False
        advanced = bool(advanced)
        expected, why = self._expect_values()       # when chosen, never later
        if why is None and not self._flush_before_switch():
            self._show_tuning_mode()        # back to the mode that is active
            return True
        permit = None
        if why is None:
            permit, why = check_tuning(self._guard(), expected, OP_MODE,
                                       {"advanced_mode"}, target=advanced)
        if why:
            self._switch_refused(why)
            self._show_tuning_mode()
            return True
        self._begin_switch("the tuning menu is switched")
        log.info("Switching the tuning menu to %s", self._mode_text(advanced))
        self._switch_started(ModeChange.start(permit))
        return True

    def _mode_not_switched(self, held=False):
        """held: the guard holds the switch that failed (it may have
        switched all the same)."""
        log.warning("Shown to the user: tuning menu not switched")
        if held:
            message = _("Could not switch the tuning menu. The change may "
                        "still have occurred. Tuning value writes and further "
                        "slot or tuning menu changes are blocked until the "
                        "required state checks pass.")
        else:
            message = _("Could not switch the tuning menu")
        self._notify(message, _("Report…"),
                     lambda: ReportDialog(self, title=message))
        self._show_tuning_mode()        # back to the mode that is active
        self._update_pending_bar()      # ... and to the status before

    def _check_tuning_mode(self):
        """Follow mode freshness. True if this path took care of the full
        read, even if the read could not be accepted."""
        mode = self.tuning_mode
        previous, identity, path = mode.current, mode.identity, mode.path
        known_context = identity is not None
        event = self._observe_tuning_mode()
        guard = self._guard()
        held = guard is not None and guard.busy
        replaced = known_context and identity != mode.identity
        if replaced or (previous is not None and mode.current is None):
            self._lose_tuning_mode(held, binding_lost=replaced)
        if replaced:
            self._device_changed()
            self.device_values["SLOT"] = None
            for attr_id in self.rows:
                self._set_value_state(attr_id, UNOBSERVED, CONTEXT_UNCONFIRMED)
        if self.device_path and mode.current is None:
            if mode.path is None and mode.identity is not None:
                if identity != mode.identity or path is not None:
                    self._mode_needs_read = False
                    if not held:
                        self._load_from_device()
                        return True
            elif mode.identity is None and not self._mode_needs_read:
                self._mode_needs_read = True
                self._update_mode_switch()
        if held or mode.current is None:
            if previous is not None or path != mode.path or held:
                self._update_mode_switch()
            return False
        if event is None:
            if previous is None or replaced:
                self._mode_needs_read = True
                slot = self.device_values.get("SLOT")
                self._load_from_device()
                current_slot = self.device_values.get("SLOT")
                if (known_context and not replaced and not self._mode_needs_read
                        and slot is not None and current_slot != slot):
                    self._tell_slot_changed(slot, current_slot)
                return True
            if self.mode_row.get_visible() and not self.mode_row.get_sensitive():
                self._update_mode_switch()      # ready for the next switch?
            return False
        self._observe_state()       # stale from now on, whatever comes back
        # A preset waiting for Apply was placed for the menu before
        self._drop_pending_preset("the tuning menu changed")
        self._drop_slot_confirmed("the tuning menu changed", every=True)
        # Values pending were bound to the menu before: dropped with what
        # they are bound to, never written into the new one
        if self.pending:
            log.info("Tuning menu changed: %d unapplied changes discarded",
                     len(self.pending))
        self._cancel_pending()
        log.info("Tuning menu changed on the wheelbase: %s",
                 self._mode_text(mode.current))
        if isinstance(self.tuning_switch, SwitchFollow):
            self.tuning_switch.settle = time.monotonic() + MODE_SETTLE_SECONDS
        current = mode.current
        self._load_from_device()
        if mode.current is not current:
            return True
        text = _("Tuning menu changed on the wheelbase: {mode}").format(
            mode=_("Advanced") if current else _("Standard"))
        self._notify(text)
        return True

    def _lose_tuning_mode(self, held, *, binding_lost):
        """Invalidate the window's observations and local pending batch once."""
        self._mode_needs_read = self._slot_unsure = True
        self._read_context = None
        discarded = bool(self.pending)
        if self.pending or self._live_timer or self._pending_preset is not None:
            reason = ("the device association is no longer valid" if binding_lost
                      else "the tuning menu mode could not be read")
            self._drop_pending_preset(reason)
            self._cancel_pending()
        self._preset_mode_unknown()
        if not held:
            for row in self.rows.values():
                row.set_baseline(None)
            if self._d1_status_context is None:
                self._set_driver_status()
        if discarded and not held:
            self._notify_discarded_tuning_changes(binding_lost=binding_lost)

    def _notify_discarded_tuning_changes(self, *, binding_lost):
        if binding_lost:
            self._notify(_("Unapplied changes were discarded because their device "
                           "association is no longer valid."))
        else:
            self._notify(_("Unapplied changes were discarded because the tuning "
                           "menu mode could not be read."))

    # -----------------------------------------------------------------------
    # Switching the slot or the tuning menu (device.SlotChange, ModeChange)
    # -----------------------------------------------------------------------
    def _flush_before_switch(self):
        """Before a switch: the changes pending (a live one still waiting
        too) are written now, bound to what they were bound to. True if
        none was pending, or each was written and read back as written;
        else False: the switch is not made (and not made later either),
        what became of the changes is told."""
        if self._live_timer:
            GLib.source_remove(self._live_timer)
            self._live_timer = 0
        if not self.pending:
            return True
        done = []
        self._flush_pending(written=done, refresh_d1_status=False)
        if not done:
            return True
        result = done[0]
        unread = [a for a in result.ok
                  if result.readback.get(a) != result.writes.get(result.paths[a])]
        if not result.failed_ids and not unread:
            return True
        log.warning("Not switched: changes before not all written (%s) or "
                    "read back as written (%s)", ", ".join(result.failed_ids)
                    or "-", ", ".join(unread) or "-")
        if not result.failed_ids:       # a failure was told already
            self._notify(_("Not switched: the changes made before weren't all "
                           "read back as written. Switch again if you still "
                           "want to."))
        return False

    def _switch_refused(self, why, slot=None):
        """A switch not written for why (device.REFUSED_*): told."""
        log.warning("Shown to the user: not switched (%s)", why)
        if why == REFUSED_VALUE and slot is not None:
            text = _("The driver can only switch to slots 1–{n}. Choose this "
                     "slot on the wheelbase.").format(n=min(SLOTS, MAX_SLOTS))
        else:
            text = refusal_text(why)
        self._notify(text)

    def _begin_switch(self, why):
        """Right before a switch is written: nothing known before holds
        for what follows it. No changes are pending (_flush_before_switch()),
        their expectation is gone; a preset waiting for Apply and the
        presets known as confirmed in slots are dropped."""
        self._cancel_pending()
        self._cancel_preset_check()
        if self._confirmed_here is not None:
            self._preset_mode_unknown()
        self._drop_pending_preset(why)
        self._drop_slot_confirmed(why, every=True)

    def _switch_started(self, change, slot=None):
        """After SlotChange/ModeChange.start(): held by the guard if it was
        written or its write failed (it may have switched all the same),
        followed then by _follow_switch(); else refused, told why."""
        guard = self._guard()
        held = guard is not None and guard.change is change
        if held:
            self.tuning_switch.follow(change)
        if change.state == CHANGE_WAITING:
            self._set_status(_("Switching: waiting for the wheelbase…"))
        elif held:                      # failed: may have switched anyway
            self.tuning_switch.told = True
            log.warning("Switch failed: %s", change.result.failed)
            self._slot_write_failed()
            if isinstance(change, ModeChange):
                self._mode_not_switched(held=True)
            else:
                self._notify_report(_(
                    "Could not switch slot. The change may still have "
                    "occurred. Tuning value writes and further slot or tuning "
                    "menu changes are blocked until the required state checks "
                    "pass."))
        elif change.result.refused:
            self._switch_refused(change.result.refused[0][1], slot)
        else:
            log.warning("Switch failed: %s", change.result.failed)
            if isinstance(change, ModeChange):
                self._mode_not_switched()
            else:
                self._notify_report(_("Could not switch slot"))
        self._update_mode_switch()
        self._update_slot_dropdown()    # the slot read until it is let go

    def _switch_state(self):
        """What release() of a switch depends on, read now and strictly:
        the tuning folder, its identity, slot and tuning menu."""
        sample = sample_tuning(self.device_path)
        self._guard().record_sample(self.device_path, sample)
        return sample

    def _follow_switch(self):
        """Follow the switch the guard holds, reading only: read back
        until it ended (told once), then, each time another state is read,
        read the wheelbase anew in full and only then ask the guard to let
        it go (release(), with the folder found now); a state without
        folder or identity, or with its slot or tuning menu not read as
        valid, is neither read anew nor asked for. Refused, it stays
        held: nothing is written meanwhile, nothing let go by time, nothing
        done before is resumed. Returns True while it is held (also in the
        tick it is let go): nothing else is followed then."""
        guard = self._guard()
        if guard is None or not guard.busy:
            return False
        change, follow = guard.change, self.tuning_switch
        follow.follow(change)
        if not change.done:
            change.poll()
            if not change.done:
                self._check_tuning_mode()
                return True
        if not follow.told:
            follow.told = True
            self._switch_ended(change)
        self._check_tuning_mode()
        state = self._switch_state()
        if state == follow.tried:
            self._update_mode_switch()
            return True         # nothing new read: not read anew each tick
        follow.tried = state
        if state is None:
            # No folder or identity, or its slot or tuning menu not read as
            # valid: no new state known for certain. Nothing read anew (no
            # Undo base taken over), release() not asked: it stays held, the
            # slot not known; another state read later is followed as usual
            log.info("Switch still held: the tuning folder, slot or tuning "
                     "menu can't be read as valid")
            self._slot_unsure = True
            self._set_status(_("Switch held: choose a tuning slot or tuning "
                               "menu on the wheelbase"))
            self._update_mode_switch()
            return True
        if state[2] not in observable_slots(state[3], self.slot_count):
            self._slot_unsure = True
            self._mode_needs_read = True
            self._read_context = None
            self.device_values["SLOT"] = state[2]
            for attr_id, row in self.rows.items():
                self._set_value_state(attr_id, UNOBSERVED, CONTEXT_UNCONFIRMED)
                row.set_baseline(None)
            why = REFUSED_NOT_PERMITTED
        else:
            self._drop_pending_preset("a switch ended")
            why = self._load_from_device(change=change, sample=state)
        if why:
            if why not in (REFUSED_NOT_PERMITTED, REFUSED_UNCHANGED):
                # The read or final probe may have differed only briefly.
                # Try a full read again even if the previous sample returns.
                follow.tried = follow.NOT_TRIED
            if why != follow.refusal:
                log.info("Switch still held: %s", why)
            follow.refusal = why
            self._set_status(
                _("Switch held: release not possible yet")
                if change.state in (CHANGE_CONFIRMED, CHANGE_ELSEWHERE)
                else _("Switch held: choose a tuning slot or tuning menu on "
                       "the wheelbase"))
            self._update_mode_switch()
            return True
        log.info("Switch let go: slot %s, tuning menu %s",
                 self.device_values.get("SLOT"),
                 self._mode_text(self.tuning_mode.current))
        if isinstance(change, ModeChange):
            follow.settle = time.monotonic() + MODE_SETTLE_SECONDS
        self._set_driver_status()
        self._update_mode_switch()
        self._update_preset_indicator()
        return True

    def _switch_ended(self, change):
        """Tell once how a switch held by the guard ended."""
        what = "tuning menu" if isinstance(change, ModeChange) else "slot"
        target = change.permit.target
        log.info("Switch of the %s to %s: %s", what, target, change.state)
        if change.state in (CHANGE_CONFIRMED, CHANGE_NOT_WRITTEN):
            return                      # read back as asked, or told already
        if change.state == CHANGE_ELSEWHERE:
            self._notify(_("The wheelbase shows another tuning slot or tuning "
                           "menu than the one chosen: the switch wasn't seen "
                           "as chosen. Choose again if you still want it."))
            return
        self._slot_write_failed()       # not read back: not known for certain
        if (not self.device_path or os.path.realpath(self.device_path)
                != change.permit.expectation.folder):
            return                      # gone or replaced: told as such
        if change.state == CHANGE_TIMED_OUT:
            # No word that the time running out made anything safe
            self._notify_report(_(
                "The requested change was not observed in the driver values "
                "in time. Tuning value writes and further slot or tuning menu "
                "changes remain blocked until the required state checks pass. "
                "A timeout does not establish that the device state is safe."))
            return
        self._notify_report(_(
            "The tuning slot or tuning menu could not be read reliably from "
            "the driver. Tuning value writes and further slot or tuning menu "
            "changes remain blocked until the required state checks pass."))

    # -----------------------------------------------------------------------
    # Text on the display of the steering wheel
    # -----------------------------------------------------------------------
    def _display_path(self):
        """The display file if it can be written, else None."""
        caps = self.capabilities
        if caps is None or not caps.can_write(capabilities.DISPLAY):
            return None
        return caps.get(capabilities.DISPLAY).paths[0]

    def _display_problem(self):
        """Why the text in the entry can't be shown, or None."""
        problem = display.check_text(self.display_entry.get_text())
        if problem is None:
            return None
        reason, detail = problem
        if reason == display.EMPTY:
            return _("Enter up to three characters.")
        if reason == display.UNSUPPORTED:
            return _("“{character}” can't be shown on the display.").format(
                character=detail)
        if reason == display.POINT:
            return _("A point or comma has to follow a character.")
        return _("Only three characters fit on the display.")

    def _update_display_group(self):
        """Let the display be used only if the driver offers it and it can
        be written, and Show only for text the display can show."""
        if not hasattr(self, "display_entry"):
            return
        caps = self.capabilities
        feature = caps.get(capabilities.DISPLAY) if caps else None
        usable = bool(feature and feature.writable)
        problem = self._display_problem() if usable else None
        if feature is None:
            status = _("No display output: no wheelbase connected, or the "
                       "driver offers none.")
        elif not usable:
            status = _("No permission to write to the display. The udev rule "
                       "of hid-fanatecff allows it for the members of its "
                       "group, usually “games”.")
        elif problem and self.display_entry.get_text():
            status = problem
        else:
            status = _("Digits, letters except K, M, V, W and X, - _ [ ] and "
                       "a space for a dark position. A point or comma after "
                       "a character lights its point.")
        self.display_status_row.set_subtitle(status)
        failed = (not usable) or bool(problem and self.display_entry.get_text())
        for widget in (self.display_status_row, self.display_entry):
            if failed:
                widget.add_css_class("error")
            else:
                widget.remove_css_class("error")
        self.display_entry.set_sensitive(usable)
        self.display_show_btn.set_sensitive(usable and problem is None)
        self.display_clear_row.set_sensitive(usable)

    def _show_display_text(self):
        """Show was clicked (or Enter pressed in the entry)."""
        path = self._display_path()
        if path is None or self._display_problem() is not None:
            self._update_display_group()
            return
        text = self._display_text_sent = self.display_entry.get_text()
        self._display_written(display.write(path, text),
                              _("Sent to the display: {text}").format(text=text))

    def _clear_display(self):
        path = self._display_path()
        if path is None:
            self._update_display_group()
            return
        self._display_text_sent = display.CLEAR_TEXT
        self._display_written(display.clear(path), _("Display cleared"))

    def _preset_display_enabled(self):
        return bool(config.get_setting(PRESET_ON_DISPLAY, False))

    def _show_preset_name(self, name, confirmed=True):
        """One optional display write after a user's preset readback."""
        if not confirmed or name is None or not self._preset_display_enabled():
            return
        context = self._verification_context()
        if context is None:
            return
        caps = capabilities.detect()
        feature = caps.get(capabilities.DISPLAY)
        hid = self.tuning_mode.identity[3]
        if (hid is None or caps.tuning != self.device_path or feature is None
                or not feature.writable or feature.paths != (os.path.join(hid, "display"),)):
            return
        path = feature.paths[0]
        try:
            if not stat.S_ISREG(os.lstat(path).st_mode):
                return
        except OSError:
            return
        if self._verification_context() != context:
            return
        text = display.name_text(name) or display.CLEAR_TEXT
        if text == self._display_shown:
            return          # Understeer wrote that last: it shows it already
        result = display.write(path, text)
        self._display_shown = text if result == display.OK else None

    def _display_written(self, result, done):
        if result == display.OK:
            self._display_shown = self._display_text_sent
            self._notify(done)
            return
        self._display_shown = None      # unknown what it shows now
        self._notify({
            display.UNAVAILABLE: _("The display is not available any more. "
                                   "Is the wheelbase still connected?"),
            display.DENIED: _("No permission to write to the display"),
        }.get(result, _("Could not write to the display")))
        self._check_capabilities()      # e.g. unplugged meanwhile

    def _on_slot_selected(self):
        """Chosen in the slot menu: bound to the wheelbase as it is now,
        the slot is written once (SlotChange: "auto" or its number, only
        one the tuning menu offers), then only read back for
        SLOT_CONFIRM_SECONDS; the slot shown stays the one read until the
        guard lets the switch go, nothing goes back by itself. Changes
        pending are written first, bound to what they were bound to; if
        not all of them are written and read back, the slot isn't
        switched, now or later."""
        index = self.slot_dropdown.get_selected()
        if not 0 <= index < len(self._slot_list):
            self._update_slot_dropdown()
            return
        slot = self._slot_list[index]
        if slot == self.device_values.get("SLOT"):
            return
        if not self._tuning_context_ready():
            self._refuse_held_switch(slot)
            self._update_slot_dropdown()
            return
        if slot not in self._menu_slots():
            self._update_slot_dropdown()
            return
        expected, why = self._expect_values()   # when chosen, never later
        if why is None and not self._flush_before_switch():
            self._update_slot_dropdown()
            return
        if why is None:
            permit, why = check_tuning(self._guard(), expected, OP_SLOT,
                                       {"SLOT"}, target=slot)
        if why:
            self._switch_refused(why, slot)
            self._update_slot_dropdown()
            return
        self._begin_switch("the slot is switched")
        log.info("Switching to slot %s", slot or "auto")
        self._switch_started(SlotChange.start(permit), slot)

    def _send_rumble(self):
        if not self.rumble_path:
            return
        a = int(self.rumble_adj["a"].get_value())
        b = int(self.rumble_adj["b"].get_value())
        dur = int(self.rumble_adj["dur"].get_value())
        if write_values({self.rumble_path: (a << 16) | (b << 8) | dur}):
            self._notify(_("Could not send rumble"))

    # -----------------------------------------------------------------------
    # Games
    # -----------------------------------------------------------------------

    def _build_games_page(self):
        old = getattr(self, "games_page", None)
        if old is not None:
            old.retire()            # nothing changes from it any more
        self.games_page = GamesPage(self)
        return self.games_page.widget

    def _check_games(self):
        """Apply a game's preset when it starts (while the app is open)."""
        try:
            # Without games nobody asks for the programs that run
            running = games.running_games() if self.games_page.games else set()
        except OSError as e:
            log.warning("Could not look for running games: %s", e)
            return GLib.SOURCE_CONTINUE
        running = {g["game"] for g in self.games_page.games
                   if games.is_running(g["game"], running)}
        try:
            launches = (games.steam_launches()
                        if any(g.startswith("steam:") for g in running) else None)
        except OSError:
            launches = None
        started, stopped = self._game_watch.update(running, launches)
        self.games_page.set_running(self._game_watch.shown())
        self._check_apply_offer()           # e.g. for a game that has ended
        for game in self.games_page.games:
            if game["game"] in stopped:
                log.info("Game stopped: %s (%s)", game["name"], game["game"])
            if game["game"] not in started:
                continue
            path = config.game_preset_path(game)
            log.info("Game started: %s (%s), preset %s, auto-apply %s",
                     game["name"], game["game"], game["preset"],
                     "on" if game["auto"] else "off")
            if game["auto"] and game["preset"] and path is None:
                log.warning("Preset %s of %s no longer exists", game["preset"],
                            game["name"])
                self._game_preset_missing(game["name"], game["preset"])
            if game["auto"] and path is not None:
                # Bound to the wheelbase as the start is seen; refused, it
                # is told and never tried again for this start
                self._apply_preset(path, game=game["name"],
                                   bound=self._capture_values())
        return GLib.SOURCE_CONTINUE

    def _error(self, heading, body):
        log.error("%s: %s", heading, body)
        d = Adw.AlertDialog(heading=heading, body=body)
        d.add_response("report", _("Report…"))
        d.add_response("ok", _("OK"))
        d.set_default_response("ok")
        d.connect("response", lambda d, r: r == "report" and
                  ReportDialog(self, title=heading, what=body))
        d.present(self)

    def report_details(self):
        """What a problem report needs to know about this window."""
        details = list(toolkit_versions().items())
        if self.device_path:
            details += [("Wheelbase", f"{model_id(self.device_path)} "
                         f"({'writable' if self.writable else 'no write access'})"),
                        ("Access", describe_access(self.device_path))]
            details += device_info.report_lines(
                device_info.collect(self.device_path))
        else:
            details.append(("Wheelbase", "not found"))
        steering = self.inputs.steering_axis()
        details.append(("Input", "{} axes, steering {}{}".format(
            len(self.inputs.axes), "found" if steering else "not found",
            f", no access to {len(self.inputs.denied)} devices"
            if self.inputs.denied else "")))
        old_rule = getattr(self, "_old_rule", None)
        details.append(("Old udev rule", "none" if old_rule is None else
                        "of an older Understeer" if old_rule == "understeer"
                        else "another file" if old_rule == "other"
                        else "can't be checked"))
        details.append(("Rumble", "not available" if not self.rumble_path else
                        "available, " + ("writable" if os.access(self.rumble_path, os.W_OK)
                                         else "not writable")))
        caps = self.capabilities or capabilities.detect()
        details += [("Hardware functions", capabilities.summary(caps)),
                    ("Driver generation", capabilities.driver_text(caps)),
                    ("Presets applied", self.check_details()),
                    ("Values not taken", self.answers.details())]
        details.append(("Language / layout", "{} / {}".format(
            config.get_text("language") or "system", self.layout)))
        return details
