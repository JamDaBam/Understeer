"""Presets: the Presets view, the Presets menu, and saving, applying,
renaming and deleting presets."""
import dataclasses
import logging
import pathlib
import stat
from types import MappingProxyType

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from .. import config, preset_search, safe_files, sharing, trash
from ..apply_result import (APPLIED, CHECKING, EMPTY, FAILED, MISMATCH, NO_DEVICE,
                            NONE_APPLICABLE, NOT_KNOWN, NOT_TAKEN, PARTLY, PENDING,
                            UNCONFIRMED, UNREAD, UNVERIFIED, WRITE_FAILED,
                            PresetApply, classify)
from ..device import (VALUE_MISSING, VALUE_READY, REFUSED_AUTO_READ_ONLY,
                      REFUSED_BUSY, REFUSED_FOLDER, REFUSED_GENERATION,
                      REFUSED_IDENTITY, REFUSED_INTERFACE, REFUSED_LOCKED,
                      REFUSED_MODE, REFUSED_NOT_PERMITTED, REFUSED_PERMIT,
                      REFUSED_SLOT, REFUSED_SPENT, REFUSED_UNCHANGED,
                      WRITE_PAUSE_S, sample_tuning)
from ..i18n import _
from ..names import free_name, menu_label
from ..settings import (SETTINGS, SETTINGS_BY_ID, SIM_DEFAULTS, TABS, changes,
                        fit_step, format_value)
from . import files, layout
from .edge_scroll import EdgeScroll
from .handlers import while_open
from .menus import menu_section
from .names import cap_row, full_name_tip, join_names, name_label, short
from .selection import Selection
from .setting_tile import OBSERVED, UNOBSERVED

log = logging.getLogger("understeer.window")


# What the active preset is known to be (preset_state), for its marks in
# the window and the tray. Only APPLIED_STATE and LIMITED_STATE tell that
# it was applied: as classify() gave it, so in a reliable batch.
APPLIED_STATE = "applied"           # applied, every setting confirmed
LIMITED_STATE = "limited"           # applied, some left out or adjusted
CHECKING_STATE = "checking"         # accepted writes awaiting a later read
UNCONFIRMED_STATE = "unconfirmed"   # not (all) confirmed by the driver's readback
PENDING_STATE = "pending"           # waits for Apply
OFFLINE_STATE = "offline"           # loaded without a wheelbase
SAVED_STATE = "saved"               # saved from the settings shown
_KEEP = object()                    # _set_active_preset(): as it was
PRESET_READBACK_MS = 250            # an observation in a later main loop turn
RECONNECT_CHECK_MS = 1000           # the driver may show other values at first

# Why values aren't written that the guard doesn't tell (its own reasons:
# device.REFUSED_*). For the log and refusal_text(), never shown as such.
NO_GUARD = "no tuning guard of the app"     # nothing is written without it
NO_EXPECTATION = "not bound to a state of the wheelbase"
OTHER_BATCH = "changes bound to another state are pending"


def refusal_text(why):
    """What the user is told of values not written (nor queued) for why:
    a reason of the guard (device.REFUSED_*) or one above. Never that
    anything was written or confirmed, nor that it is done later: what was
    refused is never tried again by itself."""
    if why == REFUSED_LOCKED:
        return _("Not written: tuning value writes are blocked for safety "
                 "after an earlier write failure. The failed value may still "
                 "be held by the driver. This restriction does not itself "
                 "block slot or tuning menu changes. Restarting Understeer "
                 "does not establish that the driver's state is safe.")
    if why == REFUSED_BUSY:
        return _("Not written: a tuning slot or tuning menu change is still "
                 "held. Tuning value writes and further changes are blocked "
                 "until the required state checks pass. Tuning value writes "
                 "may still be refused afterwards.")
    if why == REFUSED_UNCHANGED:
        return _("Not written: the wheelbase still shows the tuning slot and "
                 "tuning menu from before the switch, so the switch isn't "
                 "settled. Choose another tuning slot or tuning menu on the "
                 "wheelbase, or connect it again.")
    if why == REFUSED_AUTO_READ_ONLY:
        return _("Not written: Auto is selected, and its tuning values cannot "
                 "be changed. Choose another tuning slot to edit settings.")
    if why == REFUSED_NOT_PERMITTED:
        return _("Not written: the tuning slot of the wheelbase isn't one of "
                 "this tuning menu, so Understeer can't change its settings. "
                 "Choose a tuning slot on the wheelbase.")
    if why == REFUSED_INTERFACE:
        return _("Not written: the driver doesn't offer the tuning interface "
                 "Understeer writes to, or not completely (as far as can be "
                 "told, that of hid-fanatecff 0.3.0 or newer is needed).")
    if why == REFUSED_SLOT:
        return _("Not written: the tuning slot of the wheelbase can't be read, "
                 "or isn't the one it had when this was done. Do it again if "
                 "you still want it; nothing is done later by itself.")
    if why == REFUSED_MODE:
        return _("Not written: the tuning menu of the wheelbase can't be read "
                 "(the driver may not offer it), or isn't the one it had when "
                 "this was done. Do it again if you still want it; nothing is "
                 "done later by itself.")
    if why == REFUSED_GENERATION:
        return _("Not written: Understeer saw the tuning slot, tuning menu or "
                 "connection of the wheelbase change since this was done, even "
                 "if it is as before again. Do it again if you still want it; "
                 "nothing is done later by itself.")
    if why in (REFUSED_IDENTITY, REFUSED_FOLDER):
        return _("Not written: the wheelbase was disconnected, replaced or "
                 "connected again since this was done. Do it again if you "
                 "still want it; nothing is done later by itself.")
    if why in (REFUSED_PERMIT, REFUSED_SPENT, NO_EXPECTATION, OTHER_BATCH):
        return _("Not written: this change isn't bound to the wheelbase as it "
                 "is now. Do it again if you still want it; nothing is done "
                 "later by itself.")
    if why == NO_GUARD:
        return _("Not written: Understeer can't check the state of the "
                 "wheelbase right now.")
    return _("Not written: {reason}").format(reason=why)


def checking_status():
    """The status while the writes of a preset are checked."""
    return _("The driver accepted the preset writes. Checking the values.")


def failed_write_attempted(written):
    """Whether a value write of written (Written, or None) failed from
    write() on, as its attempted tells (device.TuningWriteResult): only
    then the guard holds value writes back (H1, device.TuningGuard.
    _values_lock()). A failure before write() sets no hold, whatever else
    of the batch was attempted."""
    if written is None:
        return False
    attempted = tuple(getattr(written, "attempted", ()) or ())
    return any(attr_id in attempted for attr_id, _error in written.errors)


def failed_write_note():
    """Told with a value write that failed from write() on
    (failed_write_attempted()): what follows from it."""
    return _("For safety, further tuning value writes are blocked. The failed "
             "value may still be held by the driver and reach the wheelbase "
             "with a later change. Nothing is retried automatically. This "
             "restriction does not itself block slot or tuning menu changes. "
             "Writing values may become possible again if the required state "
             "checks pass.")


def desktop_hold_note():
    """The short form of failed_write_note() for a desktop notification."""
    return _("Further tuning value writes are blocked for safety. Open "
             "Understeer for details.")


@dataclasses.dataclass(frozen=True)
class _PendingPreset:
    """A preset placed while values aren't written right away (no write
    access, PENDING; Apply writes them):
    what is needed to tell what became of it once Apply writes, in memory
    only. Its values as stored (a copy), the entries left out when it was
    read, and the facts of placing it (Placed: what was asked for, shown,
    queued, left out, pending before and after; copies made then). Where:
    the wheelbase and its slot in its tuning menu then. Dropped as soon as
    anything could make those facts untrue (see _take_pending_preset())."""
    path: pathlib.Path
    name: str
    values: object          # MappingProxyType of the values as stored
    ignored: tuple
    placed: object          # Placed
    device_path: str
    slot_key: tuple         # (current tuning menu mode, SLOT)


@dataclasses.dataclass(frozen=True)
class _PresetCheck:
    path: pathlib.Path
    name: str
    result: PresetApply
    context: tuple
    game: object
    show_name: bool
    details: object
    failed: tuple
    write_locked: bool
    other_deviates: bool


@dataclasses.dataclass(frozen=True)
class _SlotConfirmed:
    """A preset applied as confirmed in a slot (APPLIED, also with limits),
    every setting of it used read back and shown as it is: what is needed
    to tell, on coming back to the slot, whether the wheelbase still holds
    it as then, from the values read again there. In memory only; dropped
    as soon as anything could make it untrue (E9-b, see _follow_slot())."""
    path: pathlib.Path
    values: object          # MappingProxyType of the values as stored then
    ignored: frozenset      # the entries of its file left out then
    read: object            # MappingProxyType: id -> value read back and shown
    applied: frozenset      # the ids of it used then (supported here)
    limits: object          # MappingProxyType: id -> (lower, upper, has Auto)
    state: str              # APPLIED_STATE or LIMITED_STATE
    adjusted: object        # MappingProxyType: preset_adjusted then
    device_path: str
    slot_key: tuple         # (current tuning menu mode, SLOT)
    file_stamp: tuple


def _shows_exactly(row, value):
    """Whether the tile row (SettingTile) can show value as it is; only
    looked up, nothing is set. A choice it has; 0 of a setting with Auto
    where the hardware has Auto; else a value within the range its slider
    has now and in its steps. A value it would cut, put in its steps or
    not show at all it can't."""
    setting = row.setting
    if setting.get("kind") == "choice":
        return value in row.values
    if setting.get("auto") and value == 0:
        return row.has_auto
    return (row.adj.get_lower() <= value <= row.adj.get_upper()
            and fit_step(setting, value) == value)


def _told(ids, asked, read, always=False):
    """ids as a message names them: with the value asked for (as written)
    and the one read back where both are known and differ, e.g.
    "SHO (40 → 30)"; else the id alone, so no value is made up. always:
    with both where both are known, also if they are the same, e.g. for
    a value read back that its tile can't show: "SHO (40 → 40)"."""
    return tuple(f"{a} ({asked[a]} → {read[a]})" if a in asked
                 and read.get(a) is not None
                 and (always or read[a] != asked[a]) else a
                 for a in ids)


def not_taken_names(not_taken):
    """The settings in not_taken {id: (value written, value kept)} as told:
    "Wheel Vibration (50 %, stays at 100 %)"."""
    return ", ".join(
        _("{name} ({value}, stays at {kept})").format(
            name=_(SETTINGS_BY_ID[a]["label"]),
            value=format_value(SETTINGS_BY_ID[a], wanted),
            kept=format_value(SETTINGS_BY_ID[a], kept))
        for a, (wanted, kept) in not_taken.items())


def _details(result, foreign, skip_failed=False, uncertain=(), unshown=(),
             otherwise=(), other_unshown=(), other_unread=()):
    """What else became of the settings of a preset (PresetApply), beyond
    its outcome: short parts of a sentence, in a fixed order. foreign:
    settings pending before, not of the preset, whose write failed;
    uncertain: others written with it, of the preset active before, that
    weren't read back as written; otherwise: others again, read back as
    another value. unshown: settings of the preset read back as a value
    their tile can't show (it shows what was written), other_unshown such
    others, other_unread additional accepted writes without readback.
    Settings of the preset as written and read back where these
    differ, the others as told (_told()). Without a wheelbase only what
    was left out when it was read: what the controls show of the last
    wheelbase says nothing about any."""
    ids = ", ".join
    parts = []
    unobserved = set(result.unobserved)
    absent = tuple(a for a in result.skipped if a not in unobserved)
    if result.device and absent:
        parts.append(_("not provided by the driver: {ids}").format(ids=ids(absent)))
    if result.device and result.unobserved:
        parts.append(_("not read from the driver, not written: {ids}").format(
            ids=ids(result.unobserved)))
    if result.device and result.adjusted:
        parts.append(_("adjusted to the wheelbase: {ids}").format(
            ids=ids(result.adjusted)))
    if result.ignored:
        parts.append(_("entries this version can't use: {n}").format(
            n=len(result.ignored)))
    if result.device and not result.deferred and not result.checking:
        readings = result.readback or result.cache_readback
        ignored = {a: (result.queued[a], readings[a])
                   for a in result.not_taken if readings.get(a) is not None}
        if ignored:
            parts.append(_("not taken by the wheelbase: {names}").format(
                names=not_taken_names(ignored)))
        for status, text in (
                (WRITE_FAILED, _("could not write: {ids}")),
                (MISMATCH, _("read back otherwise: {ids}")),
                (UNREAD, _("not read back: {ids}")),
                (UNVERIFIED, _("taken as already set, not checked: {ids}"))):
            found = result.with_status(status)
            if status == UNREAD and not result.readback:
                found = tuple(a for a in found if readings.get(a) is None)
            if status == MISMATCH:      # those not shown: named with them below
                if not result.readback:
                    found = tuple(a for a in result.written if a not in result.not_taken
                                  and readings.get(a) is not None
                                  and readings[a] != result.queued[a])
                found = tuple(a for a in found if a not in unshown)
            if found and not (skip_failed and status == WRITE_FAILED):
                parts.append(text.format(ids=ids(_told(
                    found, result.queued, readings))))
        if unshown:
            parts.append(_("read back as a value that can't be shown here: "
                           "{ids}").format(ids=ids(_told(
                               unshown, result.queued, readings,
                               always=True))))
    if foreign:
        parts.append(_("other changes could not be written: {ids}").format(
            ids=ids(foreign)))
    if uncertain:
        parts.append(_("other changes not confirmed: {ids}").format(
            ids=ids(uncertain)))
    if otherwise:
        parts.append(_("other changes read back otherwise: {ids}").format(
            ids=ids(otherwise)))
    if other_unshown:
        parts.append(_("other changes read back as a value that can't be shown "
                       "here: {ids}").format(ids=ids(other_unshown)))
    if other_unread:
        parts.append(_("other changes not read back: {ids}").format(
            ids=ids(other_unread)))
    return parts


def _preset_text(name, result, foreign=(), game=None, desktop=False,
                 uncertain=(), unshown=(), otherwise=(), other_unshown=(),
                 other_unread=()):
    """What became of a preset (PresetApply), as one message, for a preset
    applied by hand, from the tray or for a game: the same outcome in the
    same words everywhere. desktop: for a notification of the desktop,
    whose title tells the game. The rest as _details() takes it."""
    cls = classify(result)
    outcome = cls.outcome
    failed = (result.with_status(WRITE_FAILED)
              if result.device and not result.deferred else ())
    partly = outcome == PARTLY and bool(failed)
    details = _details(result, foreign, skip_failed=partly, uncertain=uncertain,
                       unshown=unshown, otherwise=otherwise,
                       other_unshown=other_unshown, other_unread=other_unread)
    wrap = bool(game) and not desktop       # "BeamNG started: ..."
    if outcome == APPLIED and not cls.limited:
        text = _("Preset “{name}” matches the values read from the driver.")
    elif outcome == CHECKING:
        text = _("The driver accepted the preset writes. Checking the values.")
    elif outcome == PENDING:
        wrap = False
        if desktop:
            text = _("Preset “{name}” loaded, but not written: open Understeer "
                     "and click Apply.")
        elif game:
            text = _("{game} started: preset “{name}” loaded — click Apply to "
                     "write it")
        else:
            text = _("Preset “{name}” loaded — click Apply to write it")
    elif outcome == NO_DEVICE:
        wrap = False
        if game and desktop:
            text = _("Preset “{name}” was not applied: no wheelbase is "
                     "connected.")
        elif game:
            text = _("{game} started: preset “{name}” was not applied because "
                     "no wheelbase is connected.")
        else:
            text = _("No wheelbase is connected, so preset “{name}” was not "
                     "written.")
    elif partly:
        text = _("Preset “{name}” could not be written completely. "
                 "Failed: {names}")
    else:
        text = {
            APPLIED: _("Preset “{name}” matches the values read from the driver, with limits."),
            EMPTY: _("Preset “{name}” not applied: it holds no settings."),
            NOT_KNOWN: _("Preset “{name}” not applied: this version can use "
                         "none of its settings."),
            NONE_APPLICABLE: _("Preset “{name}” not applied: the driver "
                               "provides none of its settings here."),
            FAILED: _("Preset “{name}” could not be written."),
            PARTLY: _("Preset “{name}” was not applied completely."),
            UNCONFIRMED: _("Preset “{name}” is not confirmed by the "
                           "driver's readback."),
        }[outcome]
        if outcome == UNCONFIRMED and result.device and not result.applicable:
            # Nothing of it used: some of its settings not read (E1)
            text = _("Preset “{name}” not applied: some of its settings could "
                     "not be read from the driver.")
    text = text.format(name=short(name), game=short(game) if game else "",
                       names=", ".join(_told(failed, result.queued,
                                             result.readback or result.cache_readback)))
    if wrap:
        text = _("{game} started: {message}").format(game=short(game),
                                                     message=text)
    if details:
        if not text.endswith("."):
            text += "."
        text += " " + _("Details: {details}.").format(details="; ".join(details))
    return text


class PresetsMixin:
    """Part of TunerWindow. self.active_preset is the path of the last
    applied or saved preset, self.active_values the values stored in it."""

    def _build_presets_page(self):
        """The heading with its buttons and the search stay in place, the
        presets scroll below them."""
        page, column = layout.scroll_page()
        column.set_margin_top(6)
        page.add_css_class("undershoot-top")    # a line while scrolled down
        self.preset_scroll = EdgeScroll(page, self._mark_drop_target)
        head = self.preset_head = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_bottom=6)
        bring = layout.flow_row()
        for label, tip, action in (
                (_("Import File…"), _("Add a preset shared as a file"),
                 "win.import-preset"),
                (_("Paste Text…"), _("Add a preset shared as text or JSON"),
                 "win.paste-preset"),
                (_("Community Library…"), _("Browse presets shared online"),
                 "win.show-library")):
            button = Gtk.Button(label=label, action_name=action,
                                tooltip_text=tip)
            button.add_css_class("flat")
            bring.append(button)
        self.preset_selection = Selection(
            _("Delete"), lambda: self._rebuild_presets_list(),
            lambda keys: self._delete_presets([pathlib.Path(k) for k in keys]))
        bring.append(self._trash_button("preset"))
        bring.append(self.preset_selection.button)
        layout.section(head, _("Saved Presets"), suffix=bring)
        # What was searched for stays when the page is built again, e.g. in
        # another language
        before = getattr(self, "preset_search_entry", None)
        entry = self.preset_search_entry = Gtk.SearchEntry(
            placeholder_text=_("Search presets"), halign=Gtk.Align.START,
            margin_start=6, max_width_chars=40)
        entry.update_property([Gtk.AccessibleProperty.LABEL], [_("Search presets")])
        entry.set_text(before.get_text() if before is not None else "")
        entry.connect("search-changed", self._search_presets)
        entry.connect("stop-search", self._stop_preset_search)
        head.append(entry)
        layout.section_text(column, _("Saves all current settings under a name in "
                                      "~/.config/Understeer/."))
        # The presets without a folder, then a heading and tiles per folder;
        # all of them and the tiles above in the same columns
        self.preset_columns = layout.columns()
        self.presets_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                   spacing=12)
        column.append(self.presets_box)
        self._rebuild_presets_list()
        self.preset_head_places = (layout.content_clamp(), column)
        self._place_preset_head(False)
        view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        view.append(self.preset_head_places[0])
        view.append(page)
        return self.preset_selection.page(view)

    def _place_preset_head(self, low):
        """The heading with its buttons and the search above the presets;
        in a low window it scrolls with them, else it takes half of it."""
        fixed, column = self.preset_head_places
        head = self.preset_head
        if head.get_parent() == (column if low else fixed):
            return
        layout.margins(head, 0 if low else 12, ("top", "start", "end"))
        if low:
            fixed.set_child(None)
            column.prepend(head)
        else:
            if head.get_parent() == column:
                column.remove(head)
            fixed.set_child(head)

    def _search_presets(self, entry):
        if entry is self.preset_search_entry:   # not one replaced since
            self._rebuild_presets_list()
            self.preset_scroll.page.get_vadjustment().set_value(0)

    def _stop_preset_search(self, entry):
        """Esc in the search: empties it, then ends choosing as elsewhere
        on the page."""
        if entry.get_text():
            entry.set_text("")
        else:
            self.preset_selection.stop()

    def _what_presets_show(self, presets):
        """What the page shows of presets (config.read_presets()), besides
        which one is active: with the same, its tiles can stay."""
        return (self.preset_search_entry.get_text(), self.preset_selection.active,
                list(presets), config.list_presets_by_folder(empty=True, presets=presets))

    def _rebuild_presets_list(self, presets=None):
        """The tiles of the presets. presets: config.read_presets(), if just
        read; else the files are read here."""
        if presets is None:
            presets = config.read_presets()
        self.preset_scroll.stop()       # the tile dragged is built again too
        self._drop_targets = []
        self._preset_tiles = {}         # path: (tile, the line below its name)
        while (child := self.presets_box.get_first_child()) is not None:
            self.presets_box.remove(child)
        self.preset_columns.clear()     # all of its grids are made again here
        self._presets_shown = self._what_presets_show(presets)
        text, _choosing, _presets, groups = self._presets_shown
        searching = bool(text.strip())
        self.preset_search_entry.set_visible(bool(groups) or searching)
        self._preset_notes = {p.path: p.note for p in presets if p.note is not None}
        self._versioned_presets = {p.path for p in presets if p.versions}
        self._several_presets = sum(len(group) for _f, group in groups) > 1
        found = preset_search.matching(groups, text, self._preset_notes)
        loose = found[0][1] if found and found[0][0] is None else []
        # A folder that is gone isn't closed any more: one made later with
        # its name starts open
        self._closed_folders &= {None, *(config.folder_key(f) for f, _group in groups)}
        # key: (paths shown in it, active mark); the section of those
        # without a folder is there for a drop also while it has none
        self._folder_heads = {None: ([], self._active_folder_mark())}
        self._folders_fold = not searching      # what is found always shows
        for folder, group, _total in found:
            self._folder_heads[config.folder_key(folder)] = (
                [p for _n, p in group], self._active_folder_mark())
        self.preset_selection.available(*self._presets_to_choose())
        self.folder_flows = {}
        if not searching:
            self.presets_box.append(self._preset_actions(
                any(group for _f, group in groups)))
        elif not found:
            nothing = Gtk.Label(label=_("No presets found"), margin_top=24)
            nothing.add_css_class("dim-label")
            self.presets_box.append(nothing)
        # The presets without a folder, if there are any; dropping one on
        # their section takes it out of its folder
        self.presets_flow = layout.tile_grid(
            max_per_line=7, columns=self.preset_columns) if loose else None
        if loose or (found and not searching):
            total = found[0][2] if loose else 0
            self.presets_box.append(self._preset_section(None, loose, total))
        for folder, group, total in found:
            if folder is not None:
                self.presets_box.append(self._preset_section(folder, group, total))
        self._mark_active_folder()

    def _folder_closed(self, key):
        """Whether the folder (config.folder_key()) is shown closed; never
        while a search shows what it found."""
        return self._folders_fold and key in self._closed_folders

    def _presets_to_choose(self):
        """(the presets that can be chosen, and so deleted: only those
        shown, whether there are more in closed folders)."""
        shown, hidden = [], False
        for key, (paths, _mark) in self._folder_heads.items():
            if self._folder_closed(key):
                hidden = hidden or bool(paths)
            else:
                shown.extend(str(p) for p in paths)
        return shown, hidden

    def _close_folder(self, key, closed):
        """Note that a folder was closed or opened on the page; its presets
        can't be chosen while closed."""
        (self._closed_folders.add if closed else self._closed_folders.discard)(key)
        config.save_closed_folders(self._closed_folders)
        self.preset_selection.limit(*self._presets_to_choose())
        self._mark_active_folder()

    @staticmethod
    def _active_folder_mark():
        mark = Gtk.Label(label=_("Active preset"), visible=False)
        mark.add_css_class("accent")
        mark.add_css_class("caption-heading")
        return mark

    def _mark_active_folder(self):
        """Tell at a closed folder that the active preset is in it."""
        for key, (paths, mark) in self._folder_heads.items():
            mark.set_visible(self._folder_closed(key) and self.active_preset in paths)

    def _preset_actions(self, any_presets):
        """Making new things and the built-in preset, no drop target as a
        whole."""
        actions = layout.tile_grid(max_per_line=7, columns=self.preset_columns)
        actions.append(layout.dashed_tile(
            "list-add-symbolic", _("Save as Preset…"),
            None if any_presets else _("Saved presets appear here and in the "
                                       "Presets menu at the top."),
            action="win.save-preset"))
        folder_tile = layout.dashed_tile(
            "folder-new-symbolic", _("New Folder…"),
            _("Or drag a preset here"), clicked=lambda: self._ask_new_folder())
        self._drop_target(folder_tile, self._ask_new_folder)
        actions.append(folder_tile)
        actions.append(self._sim_defaults_tile())
        # Nothing to choose there
        actions.set_sensitive(not self.preset_selection.active)
        return actions

    def _preset_section(self, folder, group, total):
        """A folder (None: the presets without one): its heading and the
        tiles of group, those shown of the total in it; presets dropped on
        it go in, also while it is closed."""
        section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        section.add_css_class("preset-folder")
        key = config.folder_key(folder)
        revealer = Gtk.Revealer(reveal_child=not self._folder_closed(key))
        section.append(self._folder_head(folder, len(group), total, revealer))
        section.append(revealer)
        flow = self.presets_flow if folder is None else \
            layout.tile_grid(max_per_line=7, columns=self.preset_columns)
        if group:
            for name, path in group:
                flow.append(self.preset_selection.wrap(
                    self._preset_tile(name, path), str(path)))
            content = flow
        else:
            empty = Gtk.Label(label=_("Drag presets here"), wrap=True)
            empty.add_css_class("dim-label")
            empty.add_css_class("folder-empty")
            content = empty
        content.set_margin_top(8)
        revealer.set_child(content)
        if folder is not None:
            self.folder_flows[folder] = flow if group else None
        self._drop_target(section, lambda path: self._drop_preset(path, folder))
        return section

    def _folder_head(self, folder, shown, total, revealer):
        """Heading of a folder: its name, how many presets (while a search
        leaves some out: shown/total), a click on them closes or opens it
        (revealer, not during a search); then rename, delete, but not for
        folder None (no folder)."""
        head = Gtk.Box(spacing=8)
        line = Gtk.Box(spacing=8)
        if self._folders_fold:
            head.append(self._folder_toggle(config.folder_key(folder), line, revealer))
        else:
            line.set_margin_start(6)
            head.append(line)
        icon = Gtk.Image.new_from_icon_name(
            "folder-symbolic" if folder is not None else "view-grid-symbolic")
        icon.add_css_class("dim-label")
        line.append(icon)
        label = name_label(Gtk.Label(label=folder if folder is not None else
                                     _("Without Folder"), xalign=0), chars=40)
        if folder is not None:
            full_name_tip(label, folder, 30)
        label.add_css_class("heading")
        line.append(label)
        count = Gtk.Label(label=_("Presets: {n}").format(
            n=total if shown == total else f"{shown}/{total}"), xalign=0)
        count.add_css_class("dim-label")
        count.add_css_class("caption")
        line.append(count)
        line.append(self._folder_heads[config.folder_key(folder)][1])
        if folder is None:
            return head
        rename = Gtk.Button(icon_name="document-edit-symbolic",
                            tooltip_text=_("Rename Folder"))
        rename.add_css_class("flat")
        rename.connect("clicked", lambda b: self._ask_rename_folder(folder))
        head.append(rename)
        delete = Gtk.Button(icon_name="user-trash-symbolic",
                            tooltip_text=_("Delete Folder"))
        delete.add_css_class("flat")
        delete.connect("clicked", lambda b: self._ask_delete_folder(folder, total))
        head.append(delete)
        return head

    def _folder_toggle(self, key, line, revealer):
        """A button with line, the heading of a folder, and an arrow: closes
        or opens what revealer holds. Its handler doesn't hold the button:
        the tiles of a list built anew would otherwise stay in memory until
        the garbage collector finds them."""
        arrow = Gtk.Image()
        line.prepend(arrow)
        button = Gtk.Button(child=line)
        button.add_css_class("flat")
        button.add_css_class("folder-toggle")

        def show(button):
            is_open = revealer.get_reveal_child()
            arrow.set_from_icon_name("pan-down-symbolic" if is_open else "pan-end-symbolic")
            button.update_state([Gtk.AccessibleState.EXPANDED], [int(is_open)])

        def toggle(button):
            revealer.set_reveal_child(not revealer.get_reveal_child())
            show(button)
            self._close_folder(key, not revealer.get_reveal_child())

        show(button)
        button.connect("clicked", toggle)
        return button

    # -- dragging presets into folders ---------------------------------------
    def _drag_source(self, tile, path):
        """Let a preset tile be dragged, also when grabbed on a button. The
        handlers ask for the tile instead of holding it: the tile holds
        them, so it would never be freed."""
        source = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
        source.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        grab = {}

        def prepare(src, x, y):
            if self.preset_selection.active:
                return None                 # a click chooses then
            grab["at"] = (x, y)
            return Gdk.ContentProvider.new_for_value(str(path))

        def begin(src, _drag):
            tile = src.get_widget()
            x, y = grab.get("at", (0, 0))
            src.set_icon(Gtk.WidgetPaintable.new(tile), int(x), int(y))
            tile.add_css_class("dragged")
            self.preset_scroll.start()

        def end(src, *_args):
            tile = src.get_widget()
            if tile is not None:        # else built again meanwhile
                tile.remove_css_class("dragged")
            self.preset_scroll.stop()

        source.connect("prepare", prepare)
        source.connect("drag-begin", begin)
        source.connect("drag-end", end)
        tile.add_controller(source)

    def _drop_target(self, widget, dropped):
        """widget takes dragged presets: dropped(path) on a drop."""
        target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)

        def drop(_target, value, _x, _y):
            self.preset_scroll.stop()
            path = pathlib.Path(value) if isinstance(value, str) else None
            if path is None or path.parent != config.CONFIG_DIR \
                    or path.suffix != ".json" or not path.is_file():
                return False
            # After the drop has ended: the tiles are built again
            GLib.idle_add(lambda: dropped(path) and False)
            return True

        target.connect("drop", drop)
        widget.add_controller(target)
        self._drop_targets.append(widget)

    def _mark_drop_target(self, x, y):
        """Highlight what a preset dropped at x, y of the page would go to
        (None: nothing). GTK does so only when the pointer moves, so while
        the page scrolls below it, the folder that was there before stayed
        highlighted. The drop itself goes to the one below the pointer."""
        below = self.preset_scroll.page.pick(x, y, Gtk.PickFlags.DEFAULT) \
            if x is not None else None
        while below is not None and below not in self._drop_targets:
            below = below.get_parent()
        for widget in self._drop_targets:
            if widget == below:
                widget.set_state_flags(Gtk.StateFlags.DROP_ACTIVE, False)
            else:
                widget.unset_state_flags(Gtk.StateFlags.DROP_ACTIVE)

    def _drop_preset(self, path, folder):
        """A preset dropped into folder (None: out of any)."""
        self._set_preset_folder(path, self._preset_name(path), folder)

    def _preset_tile(self, name, path):
        """A tile of a saved preset: its name with a pencil and a menu for
        the rarer things, then Apply and Save Here."""
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                       css_classes=["card", "tile", "preset-tile"])
        # Two lines at most, asking for the room of a usual name: a long
        # name made every tile as wide
        # It takes the room of the row, as at a game: with a filler after
        # the pencil, a long name got less and broke inside a word
        title = name_label(Gtk.Label(label=name, xalign=0, hexpand=True),
                           lines=2, chars=16)
        full_name_tip(title, name, 16)
        title.add_css_class("preset-name")
        # Right after the name, like at a folder and a game
        rename_btn = Gtk.Button(icon_name="document-edit-symbolic",
                                valign=Gtk.Align.CENTER,
                                tooltip_text=_("Change the name of this preset"))
        rename_btn.add_css_class("flat")
        rename_btn.connect("clicked", lambda b, p=path, n=name:
                           self._ask_rename_preset(p, n))
        head = Gtk.Box(spacing=6)
        head.append(title)
        if not self.preset_selection.active:     # a check mark is there then
            head.append(rename_btn)
            head.append(self._preset_menu(path, noted=path in self._preset_notes))
        else:
            head.set_margin_end(36)
        sub = name_label(Gtk.Label(xalign=0, vexpand=True, valign=Gtk.Align.START))
        sub.add_css_class("dim-label")
        self._preset_tiles[path] = (tile, sub)
        self._mark_active_preset(path)
        apply_btn = Gtk.Button(label=_("Apply"))
        apply_btn.add_css_class("suggested-action")
        apply_btn.set_action_name("win.apply-preset")
        apply_btn.set_action_target_value(GLib.Variant("s", str(path)))
        save_btn = Gtk.Button(label=_("Save Here"))
        save_btn.set_tooltip_text(_("Save current settings to this preset"))
        save_btn.connect("clicked", lambda b, p=path:
                         self._confirm_overwrite(p))
        parts = [head, sub, apply_btn, save_btn]
        text = self._preset_notes.get(path)
        if text is not None:
            # Two lines of it, all of it when pointing there. Without its
            # line breaks: each of its lines would get two
            shown = name_label(Gtk.Label(
                label=" ".join(text.split()), xalign=0, tooltip_text=text,
                vexpand=True, valign=Gtk.Align.START), lines=2, chars=16)
            shown.add_css_class("preset-note")
            sub.set_vexpand(False)
            parts.insert(2, shown)
        for w in parts:
            tile.append(w)
        tile.set_tooltip_text(_("Drag onto a folder to put it there"))
        self._drag_source(tile, path)
        return tile

    def _mark_active_preset(self, path):
        """Show on the tile of path, if there is one, whether it is the
        active preset, and what is known of that."""
        tile, sub = self._preset_tiles.get(path, (None, None))
        if tile is None:
            return
        if path != self.active_preset:
            tile.remove_css_class("active")
            sub.set_label(path.name)
            return
        tile.add_css_class("active")
        _checked, note = self.tray_preset_mark()
        label = _("Active preset")
        sub.set_label(f"{label} · {note}" if note else label)

    def _preset_menu(self, path, noted):
        """The ⋮ button of a preset tile, like the one of a game; noted:
        the preset has a note."""
        button = Gtk.MenuButton(icon_name="view-more-symbolic",
                                valign=Gtk.Align.START,
                                tooltip_text=_("Values, Share and More"))
        button.add_css_class("flat")
        target = GLib.Variant.new_string(str(path))
        menu = Gio.Menu()
        entries = [(_("Show Values"), "win.show-preset")]
        if self._several_presets:
            entries.append((_("Compare With…"), "win.compare-preset"))
        if pathlib.Path(path) in self._versioned_presets:
            entries.append((_("Previous Versions…"), "win.preset-versions"))
        entries.append((_("Edit Note…") if noted else _("Add Note…"),
                        "win.edit-preset-note"))
        for label, action in entries:
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value(action, target)
            menu.append_item(item)
        menu.append_submenu(_("Share"), self._share_menu(button, path))
        delete = menu_section(button, "delete")
        item = Gio.MenuItem.new(_("Delete"), None)
        item.set_action_and_target_value("win.delete-preset", target)
        delete.append_item(item)
        menu.append_section(None, delete)
        button.set_menu_model(menu)
        return button

    @staticmethod
    def _share_menu(button, path):
        """The submenu in the menu of button."""
        menu = Gio.Menu()
        for label, action in ((_("Save as File…"), "win.export-preset"),
                              (_("Copy as Text"), "win.copy-preset-text"),
                              (_("Copy as JSON"), "win.copy-preset-json")):
            item = Gio.MenuItem.new(label, None)
            item.set_action_and_target_value(action,
                                             GLib.Variant.new_string(str(path)))
            menu.append_item(item)
        community = menu_section(button, "community")
        item = Gio.MenuItem.new(_("Share with Community…"), None)
        item.set_action_and_target_value("win.share-community",
                                         GLib.Variant.new_string(str(path)))
        community.append_item(item)
        menu.append_section(None, community)
        return menu

    def _sim_defaults_tile(self):
        """A built-in preset that can't be changed or deleted."""
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                       css_classes=["card", "tile", "preset-tile"])
        title = Gtk.Label(label=_("Sim Racing Defaults"), xalign=0, wrap=True)
        title.add_css_class("preset-name")
        sub = Gtk.Label(label=_("Built in · {angle}, {strength} force feedback, "
                                "no spring or damper").format(
                                    angle=format_value(SETTINGS_BY_ID["SEN"],
                                                       SIM_DEFAULTS["SEN"]),
                                    strength=format_value(SETTINGS_BY_ID["FF"],
                                                          SIM_DEFAULTS["FF"])),
                        xalign=0, wrap=True, vexpand=True, valign=Gtk.Align.START,
                        max_width_chars=30)     # else the tiles get too wide
        sub.add_css_class("dim-label")
        apply_btn = Gtk.Button(label=_("Apply"), action_name="win.apply-defaults")
        apply_btn.add_css_class("suggested-action")
        for w in (title, sub, apply_btn):
            tile.append(w)
        return tile

    def _rebuild_preset_menu(self, presets=None):
        """The Presets menu; also remembers the preset names for
        _active_name(), which runs on every change of a setting. presets:
        as in _rebuild_presets_list()."""
        groups = config.list_presets_by_folder(presets=presets)
        self._preset_names = {path: name for _f, group in groups
                              for name, path in group}
        button = self.preset_button
        button.set_menu_model(None)     # its sections are filled anew
        menu = Gio.Menu()
        if self.active_preset is not None:
            update = menu_section(button, "update")
            if self._preset_not_written():
                item = Gio.MenuItem.new(_("Apply “{name}”").format(
                    name=menu_label(self._active_name())), None)
                item.set_action_and_target_value(
                    "win.apply-preset",
                    GLib.Variant.new_string(str(self.active_preset)))
                update.append_item(item)
            update.append(_("Save to “{name}”").format(
                name=menu_label(self._active_name())), "win.update-preset")
            update.append(_("Remove “{name}” from Slot").format(
                name=menu_label(self._active_name())), "win.remove-preset-from-slot")
            menu.append_section(None, update)
        presets = menu_section(button, "presets")
        for folder, group in groups:
            target = presets
            if folder is not None:              # a folder: a submenu
                target = Gio.Menu()
                presets.append_submenu(menu_label(folder), target)
            for name, path in group:
                item = Gio.MenuItem.new(menu_label(name), None)
                item.set_action_and_target_value(
                    "win.apply-preset", GLib.Variant.new_string(str(path)))
                target.append_item(item)
        if presets.get_n_items():
            menu.append_section(None, presets)
        app = self.get_application()
        if app is not None and hasattr(app, "tray"):
            app.tray.update_menu()          # the same presets there
        manage = menu_section(button, "manage")
        manage.append(_("Save as Preset…"), "win.save-preset")
        manage.append(_("Import Preset File…"), "win.import-preset")
        manage.append(_("Paste Preset Text…"), "win.paste-preset")
        manage.append(_("Community Library…"), "win.show-library")
        manage.append(_("Manage Presets"), "win.show-presets")
        menu.append_section(None, manage)
        button.set_menu_model(menu)

    def _presets_changed(self):
        """Show the presets anew: their files, or which one is active or
        what is known of it, changed. The files are read once for all. The
        tiles are built anew only if they show something else; else they
        stay, with the focus, and tell which preset is active."""
        presets = config.read_presets()
        if self._what_presets_show(presets) != self._presets_shown:
            self._rebuild_presets_list(presets)
        else:
            for path in self._preset_tiles:
                self._mark_active_preset(path)
            self._mark_active_folder()
        self.games_page.presets_changed(presets)
        self._rebuild_preset_menu(presets)
        self._update_preset_indicator()
        self._check_apply_offer()

    def _preset_status_changed(self):
        """Refresh status where the active preset is already displayed."""
        self._update_preset_indicator()
        self._check_apply_offer()
        self._mark_active_preset(self.active_preset)
        app = self.get_application()
        if app is not None and hasattr(app, "tray"):
            app.tray.update_menu()

    def _active_name(self):
        if self.active_preset is None:
            return ""
        return self._preset_names.get(self.active_preset, self.active_preset.stem)

    def _preset_diff(self, stored):
        """[(attr id, stored value or None, current value)] that differ."""
        return changes(stored, self._collect_values())

    def _preset_not_written(self):
        """Whether the active preset was chosen without a wheelbase and one
        is connected now: still not written to it, as connecting only reads
        (_check_plugged()). The user can apply it then."""
        return (self.active_preset is not None and bool(self.device_path)
                and self.preset_state == OFFLINE_STATE)

    def _apply_not_written(self, path):
        """Apply path, as offered when the wheelbase got connected: only if
        it still is the active preset and still not written."""
        if self._preset_not_written() and self.active_preset == path:
            self._ask_apply_preset(path)

    def _unsaved_preset_changes(self):
        """The diff of the active preset if it has unsaved changes, else [].
        None while it was never written to the wheelbase connected
        (_preset_not_written()): the tiles show the wheelbase's own values
        then, and saving those would overwrite the preset."""
        return [] if self._preset_not_written() else self._changes_to_preset()

    def _changes_to_preset(self):
        """The diff of the active preset to the tiles, [] if there is none.

        Only settings stored in the preset count; older presets may hold
        just a few values. A value its tile showed otherwise when it was
        applied (e.g. a steering angle cut to the wheelbase) counts as
        shown then: no change made here."""
        if self.active_preset is None:
            return []
        diff = self._preset_diff(self._preset_reference())
        return diff if any(old is not None for _a, old, _v in diff) else []

    def _preset_reference(self):
        """The values of the active preset the tiles are compared to: as
        stored, but as shown where a tile showed another value when the
        preset was applied. active_values stay as stored, for saving."""
        reference = {}
        for attr_id, value in self.active_values.items():
            asked, shown = self.preset_adjusted.get(attr_id, (None, None))
            reference[attr_id] = shown if asked == value else value
        return reference

    def _preset_state_shown(self):
        """What the active preset is known to be, as shown, None without an
        active preset. Waiting for Apply ends with _pending_preset_gone()
        once nothing is pending; this only never shows it waiting while
        nothing is, changing nothing itself."""
        if self.active_preset is None:
            return None
        if self.preset_state == PENDING_STATE and not self.pending:
            return UNCONFIRMED_STATE
        return self.preset_state

    def _preset_mark(self):
        """(mark, tip) of the active preset next to its name: a sign and
        what it tells, with {name}; ("", "") once applied as asked for or
        saved. Apart from "•", which tells unsaved changes."""
        return {
            APPLIED_STATE: ("", _("Preset “{name}” matches the values read from the driver.")),
            CHECKING_STATE: ("…", _("The driver accepted the preset writes. Checking the values.")),
            LIMITED_STATE: ("≈", _("Preset “{name}” matches the values read "
                                   "from the driver, with limits.")),
            UNCONFIRMED_STATE: ("?", _("Preset “{name}” is not confirmed by "
                                       "the driver's readback.")),
            PENDING_STATE: ("…", _("Preset “{name}” waits for Apply.")),
            OFFLINE_STATE: ("○", _("Preset “{name}” was loaded without a "
                                   "wheelbase: nothing was written.")),
        }.get(self._preset_state_shown(), ("", ""))

    def tray_preset_mark(self):
        """(checked, note) of the active preset in the tray menu: checked
        only once applied as confirmed, note a few words on anything else
        (or "")."""
        return {
            APPLIED_STATE: (True, _("driver values match")),
            LIMITED_STATE: (True, _("driver values match with limits")),
            CHECKING_STATE: (False, _("checking driver values")),
            UNCONFIRMED_STATE: (False, _("not confirmed")),
            PENDING_STATE: (False, _("waiting for Apply")),
            OFFLINE_STATE: (False, _("not written")),
        }.get(self._preset_state_shown(), (False, ""))

    def _pending_preset_gone(self):
        """Nothing waits for Apply any more (written by Apply or with other
        values, discarded, read again, taken back by hand): a preset that
        waited for it isn't known to be applied by that, until a result of
        its own can be told (c5), and doesn't wait again for changes made
        later. What it was placed as is dropped: Apply takes it before
        anything is written (_flush_pending()), so nothing pending any more
        here means thrown away or written without it."""
        self._pending_preset = None
        if self.preset_state == PENDING_STATE:
            self.preset_state = UNCONFIRMED_STATE
            self._update_preset_indicator()
            self._rebuild_preset_menu()

    def _update_preset_indicator(self):
        if self.active_preset is None:
            self.preset_label.set_label(_("Presets"))
            self.update_action.set_enabled(False)
            return
        modified = bool(self._unsaved_preset_changes())
        name = self._active_name()
        mark, tip = self._preset_mark()
        label = f"{name} {mark}" if mark else name
        self.preset_label.set_label(f"{label} •" if modified else label)
        tips = [tip.format(name=short(name))] if tip else []
        tips.append(
            _("Preset “{name}” has unsaved changes").format(name=short(name))
            if modified else _("Apply or save a preset"))
        self.preset_button.set_tooltip_text("\n".join(tips))
        self.update_action.set_enabled(bool(self._changes_to_preset()))

    def _collect_values(self):
        """The values to save: those of the tiles that can be used, each a
        value read from the driver as it is shown or one set here (by the
        user, a preset or Undo); not a tile that shows a stand-in for a
        value read that it can't show (_shown_otherwise), nor one that
        can't be used (its value not read or not provided)."""
        if not self._live_values_usable():
            return {}
        return {a: r.get() for a, r in self.rows.items()
                if r.has_value and a not in self._shown_otherwise}

    def _save_context(self):
        """Check the wheelbase now, against the last full read, for saving
        its values: (context, generation) if it is still the device, tuning
        menu and slot read then, with nothing seen changed since and no
        switch held; else None. Reads only (the folder, SLOT, advanced_mode)
        and lets the guard see the state; separate files, so no atomic
        snapshot of the firmware is claimed. Unlike
        _verification_context() also on Auto."""
        guard = self._guard()
        if (self._shut_down or guard is None or self._context_blocked()
                or self._switch_held()):
            return None
        mode = self.tuning_mode
        sample = sample_tuning(self.device_path, mode_optional=mode.path is None)
        self._observe_state()
        context = self._value_read_context()
        if sample is None or context is None or context != self._read_context:
            return None
        if sample[1:3] != context[1:3] or (
                mode.path is not None and sample[3] != context[3]):
            return None
        return context, guard.generation(self.device_path)

    def _save_snapshot(self):
        """(values, token) to save as the current settings, or None if they
        can't be told to be the wheelbase's now: without a wheelbase the
        values set here (token None); with one, only from a context checked
        before and after reading every setting (_save_context(), equal
        both times and still the last full read's), with each setting the
        driver provides read as a valid value, so a set that is stale,
        incomplete or empty is never saved. On Auto, whose values can't be
        edited, the values are those read just now; elsewhere the tiles,
        which may hold values set here on purpose. token binds a
        confirmation to this context. Writes nothing, applies nothing."""
        if not self.device_path:
            return self._collect_values(), None
        if not self._live_values_usable():
            return None
        before = self._save_context()
        if before is None:
            return None
        reads = {a: self._read_state(a) for a in self.rows}
        if any(state not in (VALUE_READY, VALUE_MISSING)
               for state, _value, _error in reads.values()):
            return None
        if self._save_context() != before:
            return None
        # Where the tiles can't be edited, the values are those read now
        if self._values_read_only() or self._interface_blocked():
            values = {a: v for a, (state, v, _e) in reads.items()
                      if state == VALUE_READY and a not in self._shown_otherwise}
        else:
            values = self._collect_values()
        return (values, before) if values else None

    def _unsaved_now(self):
        """Tell once that nothing was saved: the settings can't be told to
        be the wheelbase's now."""
        log.info("Preset not saved: the settings of the wheelbase are not "
                 "known well enough now")
        self._notify(_("Not saved: the settings of the wheelbase aren't "
                       "read reliably right now. Try again once they are."))

    def _live_values_usable(self):
        """Whether the tiles hold values to save: without a wheelbase, those
        set here; with one, those read from it in a state known for certain
        (not while a switch is held or the slot or tuning menu isn't read as
        valid: what the tiles show may be stale then), and on Auto only if
        every value was read: a whole set, from a fresh read. Whether they
        may be edited (Auto's may not) plays no part."""
        if self._context_blocked():
            return False
        if self._values_read_only():
            return not any(state == UNOBSERVED
                           for state, _cause in self.value_states.values())
        return True

    def _preset_name(self, path):
        """The name of the preset at path, its file name if it can't be read."""
        try:
            return self._read_preset(path)[0]
        except (OSError, ValueError):
            return pathlib.Path(path).stem

    def _applicable(self, stored):
        """The values of a preset as stored (the "values" of its file) that
        count as its values here: the settings shown here, with valid
        values; also those this wheelbase doesn't support."""
        return {k: v for k, v in sharing.clean_values(stored).items()
                if k in self.rows}

    def _load_preset(self, read, path):
        """What read(path) gives, a preset read to be shown or changed; None
        after an error, which is shown."""
        try:
            return read(path)
        except (OSError, ValueError) as e:
            self._error(_("Could not load preset"), str(e))
            return None

    def _read_preset(self, path):
        """Return (name, values) of a preset file: the settings shown here,
        with valid values. Raises OSError or ValueError."""
        name, values = config.read_preset(path)
        return name, self._applicable(values)

    def _read_preset_parts(self, path):
        """(name, values, ignored) of a preset file: name and values as
        _read_preset() gives them; ignored the keys of the entries of its
        values left out: settings unknown here, invalid values. Not its
        name or folder, which are no settings. Raises OSError or
        ValueError."""
        name, stored = config.read_preset(path)
        values = self._applicable(stored)
        return name, values, tuple(k for k in stored if k not in values)

    def _follow_slot(self, fresh=False):
        """After the values were read: if the wheelbase is on another slot
        now (chosen here, on the wheelbase or after switching the tuning
        menu), the preset active before stays with the slot it was written
        to, and the preset last active in the new slot, if any, is active
        again. Only for this session, like the active preset itself. With
        the option on, the display shows the name of that preset, or is
        cleared.

        Slots are told apart by the mode of the tuning menu too: the
        Standard menu has setups of its own.

        fresh: every value was read again just now (_load_from_device()).
        Only then a preset applied as confirmed in a slot counts as applied
        again when coming back to it, if the values read are still what
        was confirmed then (_still_confirmed(), E9-b); nothing else is
        read, written or applied for that.
        """
        slot = self.device_values.get("SLOT")
        if slot is None:
            self._drop_slot_confirmed("the slot couldn't be read")
            return
        mode = self.tuning_mode.current
        if mode is None or self._mode_needs_read:
            return
        key, old = (mode, slot), self._preset_slot
        if key == old:
            # The same slot read again: what the active preset is known to
            # be stays as it is; whether it is still as confirmed, for
            # coming back here later, is looked at (the file isn't read)
            info = self._confirmed_here
            if info is not None and not (fresh and self.active_preset == info.path
                                         and self._still_confirmed(info, self.active_values)):
                self._drop_slot_confirmed("read again otherwise")
                if self.preset_state in (APPLIED_STATE, LIMITED_STATE):
                    self.preset_state = UNCONFIRMED_STATE
                    self._presets_changed()
            return
        self._preset_slot = key
        info, self._confirmed_here = self._confirmed_here, None
        if old is None:
            return          # the first slot read: the active preset is in it
        if self.active_preset is None:
            self._slot_presets.pop(old, None)
        elif not self._preset_unwritten:
            self._slot_presets[old] = self.active_preset
        # else never written there (waited for Apply and was thrown away,
        # loaded without a wheelbase, chosen before this one got connected):
        # the slot keeps the preset it had, or none
        # Kept for coming back only if still what was confirmed in that
        # slot: from what is known of it, not from the values read now,
        # which are the new slot's; else none is kept for it
        if (not self._slot_unsure and info is not None and info.slot_key == old
                and info.path == self.active_preset == self._slot_presets.get(old)
                and self.active_values == dict(info.values)
                and self.preset_state == info.state
                and self.preset_adjusted == dict(info.adjusted)
                and info.device_path == self.device_path):
            self._slot_confirmed[old] = info
        else:
            self._slot_confirmed.pop(old, None)
        path, name, values, ignored = self._slot_presets.get(key), None, {}, ()
        if path is not None:
            try:
                name, values, ignored = self._read_preset_parts(path)
            except (OSError, ValueError):
                log.info("Preset %s of slot %s is gone", path.name, slot or "auto")
                del self._slot_presets[key]
                path = None
        # Looked at once: still as confirmed, or never again
        info = self._slot_confirmed.pop(key, None)
        if (fresh and path is not None and info is not None and info.path == path
                and self._still_confirmed(info, values, ignored)):
            log.info("Slot %s: preset %s, read as confirmed before", slot or "auto",
                     path.name)
            self._set_active_preset(path, values, info.state, dict(info.adjusted))
            self._confirmed_here = info
            self._preset_unwritten = False
            return
        if info is not None:
            log.info("Slot %s: preset %s not read as confirmed before",
                     slot or "auto", info.path.name)
        # The values are the slot's now, as read: a preset found here again
        # isn't known to be applied, so it is neither checked in the tray
        # nor shown on the display as news (until c5 can tell)
        if path != self.active_preset:
            log.info("Slot %s: preset %s", slot or "auto",
                     path.name if path else "none")
            self._set_active_preset(path, values, UNCONFIRMED_STATE)
        elif path is not None:
            # The same preset as in the slot before: as stored, read just
            # now, and nothing of what its tiles showed in that slot
            self._set_active_preset(path, values, UNCONFIRMED_STATE)
        self._preset_unwritten = False      # the slot's own preset, or none

    def _slider_limits(self, ids):
        """{id: (lower, upper, has Auto)} of the sliders among ids, as they
        are now: what a value of a preset is cut or fitted to."""
        limits = {}
        for attr_id in sorted(ids):
            row = self.rows.get(attr_id)
            adj = getattr(row, "adj", None)
            if adj is not None:
                limits[attr_id] = (adj.get_lower(), adj.get_upper(), row.has_auto)
        return limits

    def _slot_confirmation(self, path, values, result, shown, state, file_stamp):
        """The _SlotConfirmed of a preset just applied as confirmed (result
        APPLIED, also limited; shown as _show_read_back() gave it), None if
        not all of it can be told again later: every setting of it used
        confirmed, read back and shown as it is, of a reliable batch, in a
        slot and tuning menu known (not switching)."""
        mode = self.tuning_mode
        slot = self.device_values.get("SLOT")
        applied = frozenset(result.applicable)
        # What the wheelbase didn't take stays as it is, too
        settled = frozenset((*result.confirmed, *result.with_status(NOT_TAKEN)))
        read = {a: shown[a] for a in result.applicable
                if a in shown and a in settled}
        if (not applied or not result.batch_reliable or self.device_path is None
                or mode.current is None or self._mode_needs_read
                or self._slot_unsure or slot is None or self._switch_held()
                or self._preset_slot != (mode.current, slot)
                or settled != applied or set(read) != applied
                or result.unobserved or self._unobserved_of(values)
                or any(self.device_values.get(a) != v for a, v in read.items())):
            log.info("Preset %s: not kept as confirmed for this slot",
                     pathlib.Path(path).name)
            return None
        return _SlotConfirmed(
            path=pathlib.Path(path), values=MappingProxyType(dict(values)),
            ignored=frozenset(result.ignored), read=MappingProxyType(read),
            applied=applied, limits=MappingProxyType(self._slider_limits(applied)),
            state=state, adjusted=MappingProxyType(dict(self.preset_adjusted)),
            device_path=self.device_path, slot_key=(mode.current, slot),
            file_stamp=file_stamp)

    def _still_confirmed(self, info, values, ignored=None):
        """Whether the values read just now are still those of the preset
        confirmed as info (_SlotConfirmed): the same wheelbase, slot and
        tuning menu (not switching); the preset with the same values (and
        entries left out, ignored, if its file was read); the same
        settings of it supported, their sliders with the same limits; each
        of them read again as then, and shown so. Looks only."""
        mode = self.tuning_mode
        if (info is None or self.device_path is None or self._slot_unsure
                or mode.current is None or self._mode_needs_read
                or info.device_path != self.device_path or self._switch_held()
                or (mode.current, self.device_values.get("SLOT")) != info.slot_key
                or dict(values) != dict(info.values)
                or ignored is not None and frozenset(ignored) != info.ignored
                or self._unobserved_of(info.values)):
            return False
        # has_value, not row.get_sensitive(): a read from another state
        # (Auto, read only; a switch held until now) comes before the
        # tiles are made editable again
        supported = frozenset(a for a in info.values if a in self.rows
                              and self.rows[a].has_value)
        return (supported == info.applied
                and self._slider_limits(info.applied) == dict(info.limits)
                and all(self.device_values.get(a) == v and self.rows[a].get() == v
                        for a, v in info.read.items()))

    def _unobserved_of(self, values):
        """The settings among values (ids) with a tile whose value isn't
        read as valid now (UNOBSERVED, also one not read back): with any
        of them a preset isn't confirmed. One not provided (NOT_PROVIDED)
        isn't among them; neither is one the window holds no state of."""
        return tuple(a for a in values if a in self.rows
                     and self.value_states.get(a, (OBSERVED,))[0] == UNOBSERVED)

    def _preset_unobserved(self, ids):
        """Settings ids can't be read reliably (any more): if one of them is
        of the active preset, applied as confirmed (also with limits), it
        isn't known to be so any more (O-3). Nothing makes it so again but
        applying it as confirmed: reading it again doesn't. Writes, reads
        and tells nothing."""
        ids = [a for a in ids if a in self.active_values]
        if (ids and self.active_preset is not None
                and self.preset_state in (APPLIED_STATE, LIMITED_STATE)):
            log.info("Preset %s: %s not read reliably, not known as applied "
                     "any more", self.active_preset.name, ", ".join(ids))
            self.preset_state = UNCONFIRMED_STATE
            self._presets_changed()

    def _slot_touched(self, attr_id):
        """attr_id changed, here (_queue()) or on the wheelbase: a setting
        of the preset confirmed in this slot isn't known to be as confirmed
        any more, also if it comes back. Others' settings change nothing."""
        info = self._confirmed_here
        if info is not None and attr_id in info.values:
            self._drop_slot_confirmed(f"{attr_id} changed")
            if self.preset_state in (APPLIED_STATE, LIMITED_STATE):
                self.preset_state = UNCONFIRMED_STATE
                self._preset_status_changed()

    def _invalidate_check_for_edit(self, attr_id):
        verification = self._preset_check
        if verification is not None and attr_id in verification.result.requested:
            self._cancel_preset_check()

    def _drop_slot_confirmed(self, why, every=False):
        """The preset confirmed in this slot isn't known to be so any more
        (why, for the log); every: nor those kept for the other slots."""
        if self._confirmed_here is not None:
            log.info("Preset %s: %s, not known as confirmed in this slot any more",
                     self._confirmed_here.path.name, why)
            self._confirmed_here = None
        if every and self._slot_confirmed:
            log.info("%s: no preset known as confirmed in a slot any more",
                     why[:1].upper() + why[1:])
            self._slot_confirmed = {}

    def _preset_mode_unknown(self):
        """The active selection stays, with no confirmation in this context."""
        self._cancel_preset_check()
        self._drop_slot_confirmed("the tuning menu mode is unknown", every=True)
        if (self.active_preset is not None
                and self.preset_state in (APPLIED_STATE, LIMITED_STATE)):
            self.preset_state = UNCONFIRMED_STATE
            self._presets_changed()

    def _slot_write_failed(self):
        """Writing the slot reported a failure, but it may have switched all
        the same (device._Write): which slot is written to isn't known until
        _load_from_device() reads it again. Until then no preset is kept or
        told as confirmed in a slot (E9-b); none known so before is any
        more. The presets of the slots stay; nothing is read or written."""
        self._slot_unsure = True
        self._drop_slot_confirmed("the slot may have switched", every=True)

    def _preset_file_written(self, path, values, ignored=None):
        """The file of preset path was written here with values (saved,
        overwritten, imported, put back): a confirmation of it, here or for
        another slot, holds only for those values, and only if its file
        had no entries left out then (they may be gone now). ignored: the
        entries its file is known to leave out now, if read (renamed): it
        holds then only if they are the ones left out then."""
        path = pathlib.Path(path)
        if self._preset_check is not None and self._preset_check.path == path:
            self._cancel_preset_check()

        def holds(info):
            if info.path != path or dict(info.values) != dict(values):
                return info.path != path
            if ignored is None:
                return not info.ignored
            return info.ignored == frozenset(ignored)
        if self._confirmed_here is not None and not holds(self._confirmed_here):
            self._drop_slot_confirmed("its file written with other values")
            if self.preset_state in (APPLIED_STATE, LIMITED_STATE):
                self.preset_state = UNCONFIRMED_STATE
        self._slot_confirmed = {k: i for k, i in self._slot_confirmed.items()
                                if holds(i)}

    def _device_changed(self):
        """A wheelbase was seen to be connected, disconnected or replaced
        (_detect_device()), before the values of the one found are read:
        nothing known of the one before holds for it. The slots and their
        presets are forgotten; the active preset stays chosen, but isn't
        known to be applied (nor waiting) any more, nor to be in a slot,
        and what its tiles showed on the wheelbase before is no reference
        for its changes any more. Nothing is written, read or shown."""
        self._cancel_preset_check()
        self._drop_apply_offer()            # made for the one before
        if self._slot_presets or self._preset_slot is not None:
            log.info("Wheelbase changed: the presets of its slots are forgotten")
        self._slot_presets, self._preset_slot = {}, None
        self._slot_confirmed, self._confirmed_here = {}, None   # E9-b
        self._slot_unsure = True            # its slot not read yet
        self._pending_preset = None         # placed for the one before
        # Values pending were bound to the one before: never written to
        # this one (reading it, _load_from_device(), drops them too)
        self._values_expected = None
        self._reconnect_check, self._reconnect_due = None, False
        if self.active_preset is None:
            return
        self._preset_unwritten = True
        self.preset_adjusted = {}
        if self.preset_state in (APPLIED_STATE, LIMITED_STATE, PENDING_STATE):
            self.preset_state = UNCONFIRMED_STATE
        self._reconnect_due = self.preset_state == UNCONFIRMED_STATE
        self._presets_changed()

    def _follow_reconnect(self):
        """After the first full read of a wheelbase that got connected: look
        a little later whether it has the values of the active preset, not
        confirmed since the wheelbase was gone (_check_reconnected())."""
        due, self._reconnect_due = self._reconnect_due, False
        if (due and self.active_preset is not None
                and self.preset_state == UNCONFIRMED_STATE):
            request = (self.active_preset, self._read_context)
            self._reconnect_check = request
            GLib.timeout_add(RECONNECT_CHECK_MS, self._check_reconnected, request)

    def _check_reconnected(self, request):
        """Read the settings of the active preset again: confirmed if every
        one of them was read twice as the preset has it, in the same slot
        and tuning menu with nothing seen changed. Else it stays not
        confirmed. Only reads, and tells nothing but the mark at its name."""
        if self._reconnect_check is not request:
            return GLib.SOURCE_REMOVE
        self._reconnect_check = None
        path, read_context = request
        context = self._verification_context()
        if (context is None or context[0] != read_context or self.pending
                or self.active_preset != path or self.preset_state != UNCONFIRMED_STATE
                or self._unobserved_of(self.active_values)):
            return GLib.SOURCE_REMOVE
        try:
            name, values, ignored = self._read_preset_parts(path)
        except (OSError, ValueError):
            return GLib.SOURCE_REMOVE
        used = tuple(a for a in values if a in self.rows and self.rows[a].has_value)
        if values != self.active_values or not used:
            return GLib.SOURCE_REMOVE
        result, observed, stamp = self._read_preset_check(_PresetCheck(
            path, name, PresetApply(
                requested=values, ignored=ignored, assumed=used,
                skipped=tuple(a for a in values if a not in used)),
            context, None, False, MappingProxyType({}), (), False, False),
            state=UNCONFIRMED_STATE)
        cls = classify(result)
        if cls.outcome != APPLIED:
            log.info("Preset %s: not confirmed after connecting", path.name)
            return GLib.SOURCE_REMOVE
        shown = {a: v for a, v in observed.items() if self.rows[a].get() == v}
        info = self._slot_confirmation(
            path, values, result, shown,
            LIMITED_STATE if cls.limited else APPLIED_STATE, stamp)
        if info is not None:
            log.info("Preset %s: its values read after connecting", path.name)
            self._confirmed_here = info
            self._preset_unwritten = False
            self.preset_state = info.state
            self._preset_status_changed()
        return GLib.SOURCE_REMOVE

    def _remove_preset_from_slot(self):
        """Take the active preset out of the slot: no preset is active any
        more, here or when coming back to the slot. Nothing is written: the
        values stay on the wheelbase and the preset file stays as it is."""
        if self.active_preset is None:
            return
        name = self._active_name()
        slot = self._preset_slot[1] if self._preset_slot else None
        log.info("Preset %s removed from slot %s", self.active_preset.name,
                 "unknown" if slot is None else slot or "auto")
        if self._preset_slot is not None:
            self._slot_presets.pop(self._preset_slot, None)
            self._slot_confirmed.pop(self._preset_slot, None)
        self._confirmed_here = None
        self._set_active_preset(None, {})
        self._notify(_("“{name}” removed from the slot, its values stay").format(
            name=short(name)))

    def _set_active_preset(self, path, values, state=_KEEP, adjusted=None):
        """Make path the active preset, with the values stored in it. state:
        what it is known to be (preset_state); left out, as it was for the
        same preset, else saved, a preset chosen without applying it.
        adjusted: {attr id: (value asked for, value shown)} of tiles that
        showed another value when it was applied."""
        path = pathlib.Path(path) if path else None
        verification = self._preset_check
        if verification is not None and (path != verification.path
                or dict(values) != dict(verification.result.requested)):
            self._cancel_preset_check()
        if path != self.active_preset:
            self._preset_unwritten = False  # another preset: see the callers
        ctx = self._pending_preset
        if ctx is not None and (path != ctx.path or dict(values) != dict(ctx.values)):
            self._pending_preset = None     # not what waits for Apply any more
        info = self._confirmed_here
        if info is not None and (path != info.path or dict(values) != dict(info.values)):
            self._drop_slot_confirmed("another preset or other values")
        if state is _KEEP:
            same = path == self.active_preset
            state = self.preset_state if same else SAVED_STATE
            if adjusted is None and same and dict(values) == self.active_values:
                adjusted = self.preset_adjusted     # the same preset as it was
        self.active_preset = path
        self.active_values = dict(values)
        self.preset_state = state if path is not None else None
        self.preset_adjusted = dict(adjusted or {})
        self._presets_changed()

    def _apply_preset(self, path, game=None, bound=None):
        """Apply a preset; game: the game it is applied for (never one
        applied because a wheelbase got connected). bound: (expectation,
        why not) as _capture_values() gave it when the user chose the
        preset or the game started; with a wheelbase its values are
        written only bound to that, else nothing of it is shown, queued or
        written, and that is told."""
        if self._tuning_edits_blocked():
            self._preset_blocked(path, game)
            return
        if not self.device_path and bound is not None and (bound[0] is not None or bound[1]):
            return
        path = pathlib.Path(path)
        try:
            name, values, ignored = self._read_preset_parts(path)
        except (OSError, ValueError) as e:
            if self._in_background:
                self.show_again()           # from the tray: show the error
            self._error(_("Could not load preset"), str(e))
            return
        log.info("Applying preset %s (%s)%s: %s", name, path.name,
                 f" for {game}" if game else "",
                 " ".join(f"{a}={v}" for a, v in values.items()))
        if self.device_path:
            expected, why = bound if bound is not None else (None, None)
            if expected is None:
                why = why or NO_EXPECTATION     # bound before a wheelbase was
            else:
                why = self._bind_values(values, expected)
            if why:
                self._preset_refused(name, why, game)
                return
        result, placed, written = self._apply_preset_values(values, ignored)
        self._finish_preset(path, name, values, result, placed, written, game,
                            show_name=game is None)

    def _preset_blocked(self, path, game=None):
        """A preset chosen (also in the tray) or started for a game while no
        value may be written: told if the driver's tuning interface isn't
        the one written to (_interface_blocked()) or the wheelbase is on
        Auto, whose values are read only (_values_read_only()), once for
        this attempt, also on the desktop while in the background. Never
        tried again later, no matter whether another slot is chosen
        afterwards. Other states in which values are blocked (a switch
        held, a state not read) stay as they were: not told here."""
        if self._interface_blocked():
            why = REFUSED_INTERFACE
        elif self._values_read_only():
            why = REFUSED_AUTO_READ_ONLY
        else:
            return
        self._tell_not_applied(self._preset_name(pathlib.Path(path)), why, game)

    def _preset_refused(self, name, why, game=None):
        """A preset whose values may not be written (why, see
        refusal_text()): nothing of it was shown, queued or written, the
        active preset stays as it was; told, also on the desktop while in
        the background. Never tried again later."""
        self._set_status(_("Not written"))
        self._tell_not_applied(name, why, game)

    def _tell_not_applied(self, name, why, game):
        """Tell that a preset was not applied (why, see refusal_text()),
        also on the desktop while in the background."""
        log.warning("Preset %s not applied%s: %s", name,
                    f" for {game}" if game else "", why)
        text = " ".join((_("Preset “{name}” was not applied.").format(
            name=short(name)), refusal_text(why)))
        self._notify(text)
        if game:
            self._notify_game_preset(game, name, "refused", text)
        elif self._in_background:           # chosen in the tray menu
            self._notify_tray_preset(name, "refused", text)

    def _apply_preset_values(self, values, ignored=()):
        """Show and write the values of a preset as _apply_values() does,
        with the same writes, reads and pending changes; tells nothing.
        Returns (PresetApply, Placed, Written or None): what became of the
        values of the preset, and the facts it was told from. Only what
        _place_values() queued is the preset's: other changes pending
        before may be written with it, they count for none of its
        settings."""
        self._pending_preset = None     # another preset: none placed before
        placed = self._place_values(values)
        device = bool(self.device_path)
        written = None
        if device and self.writable:
            written = self._write_pending()
            if written is not None:
                self._update_pending_bar()
        elif device:
            self._update_pending_bar()
        result = self._preset_result(
            values, ignored, placed, written,
            deferred=device and not self.writable and bool(placed.queued))
        return result, placed, written

    def _preset_result(self, values, ignored, placed, written, deferred):
        """The PresetApply of values placed as placed (Placed) and written
        as written (Written, None if nothing was written), None if those
        facts don't fit together. Only what _place_values() queued is the
        preset's, matched by the exact paths written (Written). deferred:
        its settings wait for Apply."""
        device = bool(self.device_path)
        own = dict(placed.queued)
        ok, failed, readback = (), (), {}
        if written is not None:
            ok = tuple(a for a in own if a in written.ok)
            failed = tuple(a for a in own if a in written.failed_ids)
            readback = {a: written.readback[a] for a in own
                        if a in written.readback}
        # Left out as their value couldn't be read (E1): not known to be
        # left out for good; without a wheelbase they say nothing
        unobserved = (tuple(a for a, why in placed.skipped.items()
                            if why == "not read") if device else ())
        try:
            return PresetApply(
                requested=values, ignored=ignored, skipped=tuple(placed.skipped),
                unobserved=unobserved,
                adjusted=placed.adjusted, queued=own, written=ok, failed=failed,
                not_taken=tuple(a for a in ok if a in written.not_taken),
                cache_readback=readback, device=device, deferred=deferred,
                checking=bool(ok and not failed and not unobserved),
                # The value known for the wheelbase matched, but it isn't
                # known to be the wheelbase's now: not written, not confirmed
                assumed=placed.left_out)
        except ValueError:
            # Facts that don't fit together: a bug. What was written stays
            # written; _finish_preset() tells that nothing is confirmed.
            log.exception("What became of the values of a preset can't be told")
            log.warning("Their facts: requested %s, ignored %s, skipped %s, "
                        "shown %s, queued %s, left out %s, written %s",
                        dict(values), ignored, dict(placed.skipped),
                        dict(placed.shown), own, placed.left_out, written)
            return None

    def _finish_preset(self, path, name, values, result, placed, written,
                       game=None, show_name=True):
        """After the values of a preset were applied (_apply_preset_values()):
        the active preset and what it is known to be, Undo, the display and
        the messages, all as classify() tells the result. Returns that
        Classification, None if result is None (it couldn't be told).
        show_name: the application was explicitly requested by the user."""
        self._drop_apply_offer()
        self._offline_game = game
        # Whatever it was, a preset was applied in this slot: the one
        # confirmed here before isn't known to be so any more; only one
        # applied as confirmed now is (E9-b, below)
        if written is not None:
            self._keep_preset_baselines(written.attempted)
        if result is None:
            self._cancel_preset_check()
            self._finish_untold(name, written, game)
            return None
        cls = classify(result)
        outcome = cls.outcome
        own = set(placed.queued)
        foreign = (tuple(a for a in written.failed_ids if a not in own)
                   if written is not None else ())
        uncertain = ()
        path = pathlib.Path(path)
        log.info("Preset %s: %s%s, confirmed: %s", path.name, outcome,
                 " (limited)" if cls.limited else "",
                 " ".join(result.confirmed) or "none")
        # The tiles of what was written show what was read back, where they
        # can as it is: the wheelbase's values, of the preset or not. That
        # confirms nothing and changes nothing of the result told above.
        shown, unshown = (self._show_read_back(written.readback, written.paths)
                          if written is not None else ({}, {}))
        state = {APPLIED: LIMITED_STATE if cls.limited else APPLIED_STATE,
                 CHECKING: CHECKING_STATE,
                 UNCONFIRMED: UNCONFIRMED_STATE, PENDING: PENDING_STATE,
                 NO_DEVICE: OFFLINE_STATE}.get(outcome)
        if outcome == PARTLY and result.written:
            state = UNCONFIRMED_STATE       # some of it confirmed, not all
        if outcome == UNCONFIRMED and not result.applicable:
            state = None        # none of it used (E1): nothing of it applied
        if state is not None:
            self._cancel_preset_check()
            self._drop_slot_confirmed("another application")
            adjusted = {a: (values[a], v) for a, v in result.adjusted.items()}
            # A tile of it showing the value read back: compared to that,
            # so that only a change by hand counts as one ("•"); whether
            # it was applied stays with the state, the mark and the message
            for attr_id in placed.queued:
                if attr_id not in shown:
                    continue                # shows what was written, as before
                if shown[attr_id] == values[attr_id]:
                    adjusted.pop(attr_id, None)
                else:
                    adjusted[attr_id] = (values[attr_id], shown[attr_id])
            self._set_active_preset(path, values, state, adjusted)
            # Waiting for Apply or loaded without a wheelbase: nothing of it
            # written (NF-2, E10); else written, whatever its result
            self._preset_unwritten = state in (PENDING_STATE, OFFLINE_STATE)
            if state == PENDING_STATE:
                # What it was placed as, for Apply (_take_pending_preset())
                self._pending_preset = _PendingPreset(
                    path=pathlib.Path(path), name=name,
                    values=MappingProxyType(dict(values)),
                    ignored=tuple(result.ignored), placed=placed,
                    device_path=self.device_path,
                    slot_key=(self.tuning_mode.current,
                              self.device_values.get("SLOT")))
        else:
            # Nothing of it applied: the preset active before stays. It
            # isn't known to be applied any more where a setting of it was
            # written with this and not read back as written; a write of
            # other settings, or one read back as written, changes nothing
            # of it ("•" tells a value that differs from it).
            uncertain = self._unconfirmed_of_active(written)
            if uncertain and self.preset_state in (APPLIED_STATE, LIMITED_STATE):
                self.preset_state = UNCONFIRMED_STATE
            self._presets_changed()
            uncertain = tuple(a for a in uncertain
                              if a not in own and a not in foreign)
        if outcome == NO_DEVICE:
            # Without a wheelbase the preset is what the tiles compare to and
            # what Undo goes back to, as before: there is nothing to read
            for row in self.rows.values():
                row.set_baseline(row.get())
        # Other settings written with it: as written and read back
        asked = ({a: written.writes[p] for a, p in written.paths.items()}
                 if written is not None else {})
        read = written.readback if written is not None else {}
        others = tuple(a for a in asked if a not in own)
        other_unread = tuple(a for a in others if a not in foreign
                             and a not in uncertain and read.get(a) is None)
        otherwise = tuple(a for a in others if a not in foreign
                          and a not in uncertain and a not in unshown
                          and read.get(a) is not None and read[a] != asked[a])
        how = dict(foreign=_told(foreign, asked, read),
                   uncertain=_told(uncertain, asked, read),
                   unshown=tuple(a for a in placed.queued if a in unshown),
                   otherwise=_told(otherwise, asked, read),
                   other_unshown=_told(tuple(a for a in others if a in unshown),
                                       asked, read, always=True),
                   other_unread=other_unread)
        deviates = any(a in unshown and unshown[a] != asked[a] for a in others)
        if outcome == CHECKING:
            context = self._verification_context()
            if context is not None:
                verification = _PresetCheck(
                    path, name, result, context, game,
                    show_name and self._preset_display_enabled(), MappingProxyType(how),
                    written.failed_ids, failed_write_attempted(written), deviates)
                self._preset_check = verification
                GLib.timeout_add(PRESET_READBACK_MS, self._check_preset, verification)
                self._set_status(checking_status())
            else:
                self.preset_state = UNCONFIRMED_STATE
                self._preset_status_changed()
                result = dataclasses.replace(result, checking=False)
                cls = classify(result)
                outcome = cls.outcome
        # Others not shown that were read back otherwise: not confirmed
        # either, whatever the tile shows (the preset's own: in outcome)
        text = _preset_text(name, result, game=game, **how)
        if written is not None and written.failed:
            self._report_written(written, text)
        elif outcome != CHECKING:
            # While checking, only the status tells it: the result follows
            # in a message of its own (_check_preset())
            if (outcome == PARTLY or outcome == UNCONFIRMED and result.applicable
                    or uncertain or otherwise or deviates):
                self._set_status(_("Not confirmed by the driver's readback"))
            elif other_unread:
                self._set_status(_("Written, not read back: {names}").format(
                    names=", ".join(other_unread)))
            elif unshown:
                self._set_status(_("Some values of the wheelbase can't be "
                                   "shown here"))
            self._notify(text)
        desktop = _preset_text(name, result, game=game, desktop=True, **how)
        if failed_write_attempted(written):
            desktop = f"{desktop} {desktop_hold_note()}"
        if game:
            self._notify_game_preset(game, name, outcome, desktop)
        elif self._in_background:           # chosen in the tray menu
            self._notify_tray_preset(name, outcome, desktop)
        return cls

    def _show_read_back(self, readback, ids):
        """The tiles of ids, set to the value
        read back, silently: nothing is queued, written or read by that,
        and nothing confirmed. Only where a tile, shown and not greyed out,
        can show that value as it is (_shows_exactly()); else it keeps what
        it showed. Returns (shown, unshown), both {id: value read back}:
        shown where the tile shows that value now (also if it did before),
        unshown where it doesn't: no tile, greyed out, a value it can't
        show, or one it took otherwise after all. Ids not read back (None)
        are in neither."""
        shown, unshown, moved = {}, {}, []
        for attr_id in ids:
            read = readback.get(attr_id)
            if read is None:
                continue
            row = self.rows.get(attr_id)
            if row is None or not row.row.get_sensitive():
                unshown[attr_id] = read
                continue
            before = row.get()
            if read == before:
                shown[attr_id] = read       # shown as it is: nothing set
                continue
            if not _shows_exactly(row, read):
                unshown[attr_id] = read
                continue
            row.set(read, silent=True)
            if row.get() != read:
                # Looked up as one it shows, shown otherwise after all:
                # back to what it showed, the tiles only
                taken = row.get()
                row.set(before, silent=True)
                if row.get() == before:
                    log.warning("Tile %s took %s for %s read back; shows "
                                "%s again", attr_id, taken, read, before)
                else:
                    log.warning("Tile %s shows %s: neither %s read back "
                                "nor %s shown before", attr_id, row.get(),
                                read, before)
                unshown[attr_id] = read
                continue
            moved.append(f"{attr_id}={read}")
            shown[attr_id] = read
        for attr_id in shown:
            # Shows the value read back as it is: no stand-in any more
            self._shown_otherwise.discard(attr_id)
        if moved or unshown:
            log.info("Tiles set to the values read back: %s; not shown as read "
                     "back: %s", " ".join(moved) or "none",
                     " ".join(f"{a}={v}" for a, v in unshown.items()) or "none")
        return shown, unshown

    def _cancel_preset_check(self):
        if self._preset_check is not None:
            self._preset_check = None
            if self.status_label.get_label() == checking_status():
                self._set_driver_status()   # nothing is being checked now
            if self.preset_state == CHECKING_STATE:
                self.preset_state = UNCONFIRMED_STATE
                self._preset_status_changed()

    @staticmethod
    def _preset_file_stamp(path):
        try:
            found = pathlib.Path(path).lstat()
        except OSError:
            return None
        if stat.S_ISREG(found.st_mode):
            return found.st_dev, found.st_ino, found.st_ctime_ns, found.st_size
        return None

    def _preset_file_matches(self, verification, stamp):
        if stamp is None:
            return False
        try:
            name, values, ignored = self._read_preset_parts(verification.path)
        except (OSError, ValueError):
            return False
        return (name == verification.name and values == verification.result.requested
                and ignored == verification.result.ignored
                and self._preset_file_stamp(verification.path) == stamp)

    def _check_confirmed_preset_file(self):
        info = self._confirmed_here
        if info is None:
            return
        stamp = self._preset_file_stamp(info.path)
        if stamp == info.file_stamp:
            return
        if stamp is not None:
            try:
                _name, values, ignored = self._read_preset_parts(info.path)
            except (OSError, ValueError):
                pass
            else:
                if (values == info.values and frozenset(ignored) == info.ignored
                        and self._preset_file_stamp(info.path) == stamp):
                    self._confirmed_here = dataclasses.replace(info, file_stamp=stamp)
                    return
        self._drop_slot_confirmed("its file changed")
        self.preset_state = UNCONFIRMED_STATE
        self._presets_changed()

    def _read_preset_check(self, verification, state=CHECKING_STATE):
        """Read every applicable value within one verified context, while
        the preset is known as state."""
        result = verification.result
        stamp = self._preset_file_stamp(verification.path)
        if (self.active_preset != verification.path or self.preset_state != state
                or self._verification_context() != verification.context
                or not self._preset_file_matches(verification, stamp)):
            return result, {}, stamp
        self.answers.look(self.device_path)
        reads = {a: self._read_state(a) for a in result.applicable}
        limitations_hold = all(a not in self.rows
                               or self._read_state(a)[0] == VALUE_MISSING
                               for a in result.skipped)
        if (not limitations_hold or self._verification_context() != verification.context
                or self._preset_file_stamp(verification.path) != stamp):
            return result, {}, stamp
        observed = {a: value for a, (state, value, _) in reads.items()
                    if state == VALUE_READY}
        unchanged = tuple(a for a in result.assumed if observed.get(a)
                          == result.adjusted.get(a, result.requested[a]))
        not_taken = self._not_taken()
        result = dataclasses.replace(
            result, checking=False, unchanged=unchanged,
            not_taken=tuple(a for a in result.written
                            if not_taken.get(a, (None,))[0] == result.queued[a]),
            assumed=tuple(a for a in result.assumed if a not in unchanged),
            readback={a: observed.get(a) for a in result.written})
        return result, observed, stamp

    # For a problem report: presets looked at again after they were written,
    # those with a value read back otherwise, and these values of the last one
    _presets_checked = _presets_otherwise = 0
    _last_otherwise = ""

    def _record_check(self, path, result):
        """Log whether the values written of a preset (its result, as read
        a moment later) are still there, and keep it for a problem report:
        whether a driver or wheelbase loses some can't be told from here.
        Those the wheelbase didn't take are told apart (answers.Answers)."""
        read = {a: (result.readback or {}).get(a) for a in result.written
                if a not in result.not_taken}
        if not read or None in read.values():
            return                          # not all of them read
        self._presets_checked += 1
        otherwise = ", ".join(f"{a} {result.queued[a]} → {v}"
                              for a, v in read.items() if v != result.queued[a])
        if not otherwise:
            log.info("Preset %s: all %d values read back as written", path.name,
                     len(read))
            return
        self._presets_otherwise += 1
        self._last_otherwise = otherwise
        log.warning("Preset %s: of %d values written, read back otherwise "
                    "(written → read): %s; pause between them %d ms", path.name,
                    len(read), otherwise, round(WRITE_PAUSE_S * 1000))

    def check_details(self):
        """The line about it in a problem report."""
        if not self._presets_checked:
            return "none checked"
        text = f"{self._presets_checked} checked, "
        if not self._presets_otherwise:
            return text + "all as written"
        return text + (f"{self._presets_otherwise} read back otherwise, "
                       f"last (written → read): {self._last_otherwise}")

    def _check_preset(self, verification):
        """Consume this application's later observation and publish its result."""
        if self._preset_check is not verification:
            return GLib.SOURCE_REMOVE
        self._preset_check = None
        result, observed, stamp = self._read_preset_check(verification)
        self._record_check(verification.path, result)
        cls = classify(result)
        info = None
        for attr_id, value in observed.items():
            if value != self.device_values.get(attr_id):
                self._invalidate_preset_baseline(attr_id)
            self._set_value_state(attr_id, OBSERVED, value=value)
        previously_unshown = {a: observed[a] for a in verification.details["unshown"]
                              if a in observed and result.cache_readback.get(a) == observed[a]}
        shown, unshown = self._show_read_back(
            observed, (a for a in observed if a not in previously_unshown))
        unshown.update(previously_unshown)
        if observed:
            adjusted = {a: (result.requested[a], v) for a, v in result.adjusted.items()}
            for attr_id, value in shown.items():
                if value != result.requested[attr_id]:
                    adjusted[attr_id] = (result.requested[attr_id], value)
            self.preset_adjusted = adjusted
        if cls.outcome == APPLIED:
            state = LIMITED_STATE if cls.limited else APPLIED_STATE
            info = self._slot_confirmation(verification.path, result.requested,
                                           result, shown, state, stamp)
        if info is not None:
            self._confirmed_here = info
            self._preset_unwritten = False
            for attr_id in result.written:
                self.rows[attr_id].set_baseline(shown[attr_id])
                self._preset_baselines[attr_id] = shown[attr_id]
        self.preset_state = info.state if info is not None else UNCONFIRMED_STATE
        how = dict(verification.details, unshown=tuple(unshown))
        if info is None and (result.checking or cls.outcome == APPLIED):
            text = desktop = _("Preset “{name}” is not confirmed by the driver's readback.").format(
                name=short(verification.name))
        else:
            text = _preset_text(verification.name, result, game=verification.game, **how)
            desktop = _preset_text(verification.name, result, game=verification.game,
                                   desktop=True, **how)
        if verification.failed:
            self._set_status(_("Write failed: {names}").format(
                names=", ".join(verification.failed)))
            if verification.write_locked:
                text = f"{text} {failed_write_note()}"
                desktop = f"{desktop} {desktop_hold_note()}"
        elif info is None or how["uncertain"] or how["otherwise"] or verification.other_deviates:
            self._set_status(_("Not confirmed by the driver's readback"))
        elif how["other_unread"]:
            self._set_status(_("Written, not read back: {names}").format(
                names=", ".join(how["other_unread"])))
        else:
            self._set_driver_status()
        self._preset_status_changed()
        if verification.failed:
            self._notify_report(text)
        else:
            self._notify(text)
        if verification.game:
            self._notify_game_preset(verification.game, verification.name,
                                     self.preset_state, desktop)
        elif self._in_background:
            self._notify_tray_preset(verification.name, self.preset_state, desktop)
        if info is not None and verification.show_name:
            # The original user action owns this callback. It is dispatched
            # once and independently of ordinary read-only refreshes.
            request = self._preset_display_request = (verification, info)
            GLib.idle_add(self._display_checked_preset, request)
        return GLib.SOURCE_REMOVE

    def _display_checked_preset(self, request):
        if self._preset_display_request is not request:
            return GLib.SOURCE_REMOVE
        self._preset_display_request = None
        verification, info = request
        if (self._confirmed_here is info and self.active_preset == verification.path
                and self._preset_file_matches(verification, info.file_stamp)
                and self._verification_context() == verification.context
                and all(self._read_state(a)[:2] == (VALUE_READY, v)
                        for a, v in info.read.items())
                and self._verification_context() == verification.context):
            self._show_preset_name(verification.name)
        return GLib.SOURCE_REMOVE

    def _pending_preset_touched(self, attr_id):
        """attr_id is queued (or taken out) after the pending preset was
        placed (_queue(), not while it is placed: it isn't there yet). A
        setting of it, also one left out as there already: what Apply
        writes of it isn't what it was placed as any more, even if the same
        value comes back. Others' settings change nothing of it."""
        ctx = self._pending_preset
        if ctx is not None and attr_id in ctx.placed.shown:
            log.info("Preset %s: %s changed while waiting for Apply, its result "
                     "won't be told", ctx.path.name, attr_id)
            self._pending_preset = None

    def _pending_preset_valid(self, ctx):
        """Whether what Apply would write now is still what the pending
        preset ctx (_PendingPreset) was placed as; looks only, keeps it as
        it is. Still the active preset, waiting, with the same values; the
        same wheelbase, slot and tuning menu (not switching), still without
        write access; each of its queued values still pending as queued.
        A change seen meanwhile (one of its settings, the wheelbase, the
        tuning menu) dropped it already: equal again isn't enough."""
        mode = self.tuning_mode
        return (ctx is not None and self.active_preset == ctx.path
                and self.preset_state == PENDING_STATE
                and self.active_values == dict(ctx.values)
                and self.device_path is not None
                and self.device_path == ctx.device_path and not self.writable
                and not self._switch_held()
                and mode.current is not None and not self._mode_needs_read
                and (mode.current, self.device_values.get("SLOT")) == ctx.slot_key
                and all(attr_id in self.pending and self.pending[attr_id] == value
                        for attr_id, value in ctx.placed.queued.items()))

    def _drop_pending_preset(self, why):
        """Something seen that makes what a waiting preset was placed as
        untrue (why, for the log), however it looks later: dropped."""
        if self._pending_preset is not None:
            log.info("Preset %s: %s while waiting for Apply, its result won't "
                     "be told", self._pending_preset.path.name, why)
            self._pending_preset = None

    def _take_pending_preset(self):
        """Before Apply writes (_flush_pending()): the pending preset if
        what is written still is what it was placed as
        (_pending_preset_valid()), else None; none is kept either way."""
        ctx, self._pending_preset = self._pending_preset, None
        if ctx is None:
            return None
        if not self._pending_preset_valid(ctx):
            log.info("Preset %s: not what was placed any more, its result "
                     "won't be told", ctx.path.name)
            return None
        return ctx

    def _finish_pending_preset(self, ctx, written):
        """After Apply wrote what the pending preset ctx (_PendingPreset)
        was placed as, with written (Written) the facts of that write: what
        became of it, told as for a preset applied right away, from the
        facts of then and of this write. A complete later read can confirm
        the application and dispatch its optional display action."""
        result = self._preset_result(ctx.values, ctx.ignored, ctx.placed,
                                     written, deferred=False)
        cls = self._finish_preset(ctx.path, ctx.name, ctx.values, result,
                                  ctx.placed, written, None)
        if cls is None or cls.outcome != APPLIED:
            # Only applied as confirmed (also with limits) is it known to be
            # in this slot now; else it stays out of it, the slot keeps the
            # preset it had (R3)
            self._preset_unwritten = True
        return cls

    def _unconfirmed_of_active(self, written):
        """The settings of the active preset written in written (Written)
        that weren't read back as written: failed, not read back, or read
        back as another value. In the order written."""
        if written is None:
            return ()
        return tuple(
            a for a, p in written.paths.items() if a in self.active_values
            and (a in written.failed_ids or written.readback.get(a) is None
                 or written.readback[a] != written.writes[p]))

    def _finish_untold(self, name, written, game):
        """What became of the values of a preset couldn't be told (see
        _apply_preset_values()): what was written stays as it is, nothing
        of it counts as applied, the preset active before stays but isn't
        confirmed (nor waiting) any more, and that is told, with what is
        known of failed writes and a way to report it."""
        self._drop_slot_confirmed("application results could not be matched")
        if self.preset_state in (APPLIED_STATE, LIMITED_STATE, PENDING_STATE):
            self.preset_state = UNCONFIRMED_STATE
        self._presets_changed()
        text = _("Preset “{name}”: what became of it could not be told for "
                 "certain.").format(name=short(name))
        parts = []
        if written is not None and written.failed_ids:
            parts.append(_("could not write: {ids}").format(
                ids=", ".join(written.failed_ids)))
        if parts:
            text += " " + _("Details: {details}.").format(details="; ".join(parts))
        desktop = text
        if failed_write_attempted(written):
            desktop = f"{desktop} {desktop_hold_note()}"
        if game:
            text = _("{game} started: {message}").format(game=short(game),
                                                         message=text)
        if written is not None and written.failed:
            self._report_written(written, text)
        else:
            self._set_status(_("Not confirmed by the driver's readback"))
            self._notify_report(text)
        if game:
            self._notify_game_preset(game, name, "untold", desktop)
        elif self._in_background:
            self._notify_tray_preset(name, "untold", desktop)

    def bind_from_tray(self):
        """At a click in the tray menu itself, before anything waits: what
        the preset chosen is bound to (_capture_values()); reads only."""
        return self._capture_values()

    def apply_from_tray(self, path, bound=None):
        """A preset chosen in the tray menu. Unsaved changes of the active
        preset would be lost: then the window opens and asks first. bound:
        what bind_from_tray() gave at the click, handed on unchanged; none
        given, it is bound to nothing (with a wheelbase it isn't applied):
        never bound here, after the click."""
        log.info("Preset %s chosen in the tray menu", pathlib.Path(path).name)
        if bound is None:
            bound = (None, NO_EXPECTATION)
        if self._unsaved_preset_changes() or self._save_dialog is not None:
            self.show_again()
        self._ask_apply_preset(path, bound)

    def _notify_tray_preset(self, name, outcome, text):
        """While the window is closed, the only sign of what became of a
        preset chosen in the tray menu; text: as _preset_text() tells it."""
        log.info("Notification for the tray: preset %s %s", name, outcome)
        self._desktop_notify("tray-preset", "Understeer", text)

    def _show_preset(self, path):
        """The values of a preset, by tab, without applying it; those that
        differ from the current settings are marked."""
        path = pathlib.Path(path)
        loaded = self._load_preset(self._read_preset, path)
        if loaded is None:
            return
        name, values = loaded
        current = self._collect_values()
        differ = {a for a, v in values.items() if a in current and current[a] != v}
        dialog = self.fit_dialog(Adw.Dialog(title=short(name)))
        apply_btn = Gtk.Button(label=_("Apply"))
        apply_btn.add_css_class("suggested-action")
        self.apply_preset_action.bind_property(
            "enabled", apply_btn, "sensitive", GObject.BindingFlags.SYNC_CREATE)

        def apply(_button):
            dialog.close()
            self._ask_apply_preset(path)

        while_open(dialog, apply_btn, "clicked", apply)
        header = Adw.HeaderBar()
        header.pack_start(apply_btn)
        page = Adw.PreferencesPage()
        if differ:
            note = _("Settings that differ from the current ones: {n}. Their "
                     "current value is shown below them.").format(n=len(differ))
        else:
            note = _("The current settings match this preset.")
        page.set_description(note)
        own_note = config.preset_note(path)
        if own_note is not None:
            about = Adw.PreferencesGroup(title=_("Note"))
            about.add(Gtk.Label(label=own_note, xalign=0, wrap=True,
                                wrap_mode=Pango.WrapMode.WORD_CHAR))
            page.add(about)
        for group in self._value_groups(values, differ, current):
            page.add(group)
        toolbar = Adw.ToolbarView(content=page)
        toolbar.add_top_bar(header)
        dialog.set_child(toolbar)
        log.info("Showing the values of preset %s", path.name)
        dialog.present(self)

    @staticmethod
    def _value_groups(values, differ=frozenset(), current=None):
        """The values of a preset as Adw.PreferencesGroups, one per tab with
        values; those in differ also show their current value."""
        groups = []
        for tab, title in TABS:
            # Group titles are markup: "Pedals & Paddles"
            group = Adw.PreferencesGroup(title=GLib.markup_escape_text(_(title)))
            for setting in SETTINGS:
                attr_id = setting["id"]
                if setting["page"] != tab or attr_id not in values:
                    continue
                row = Adw.ActionRow(title=_(setting["label"]))
                row.set_use_markup(False)
                value = Gtk.Label(label=format_value(setting, values[attr_id]),
                                  css_classes=["numeric"])
                if attr_id in differ:
                    row.set_subtitle(_("Now: {value}").format(
                        value=format_value(setting, current[attr_id])))
                    value.add_css_class("heading")
                    value.add_css_class("accent")
                row.add_suffix(value)
                group.add(row)
            if any(s["page"] == tab and s["id"] in values for s in SETTINGS):
                groups.append(group)
        return groups

    def _notify_game_preset(self, game, name, outcome, text):
        """While the window is closed, tell with a notification of the
        desktop what became of the preset of a game that started; text: as
        _preset_text() tells it."""
        if not self._in_background or not config.get_setting(
                "game_notifications", True):
            return
        title = _("{game} started").format(game=short(game))
        log.info("Notification for %s: preset %s %s", game, name, outcome)
        self._desktop_notify("game-preset", title, text)

    def _game_preset_missing(self, game, preset):
        """A game started whose preset (its file name) is gone: told in the
        window and, also while that is open behind the game, on the
        desktop, unless its notifications are switched off."""
        text = _("The preset “{name}” set for it no longer exists.").format(
            name=short(pathlib.Path(preset).stem))
        self._notify(_("{game} started: {message}").format(game=short(game),
                                                           message=text))
        if config.get_setting("game_notifications", True):
            self._desktop_notify("game-preset", _("{game} started").format(
                game=short(game)), text)

    def _show_changes(self, dialog, diff):
        """Show diff in an Adw.AlertDialog, wide enough for its columns."""
        dialog.set_extra_child(self._changes_list(diff))
        if hasattr(dialog, "set_prefer_wide_layout"):         # Libadwaita 1.6
            dialog.set_prefer_wide_layout(True)

    def _changes_list(self, diff):
        """Setting, before → after in aligned columns; scrolls when long."""
        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")
        for attr_id, old, new in diff:
            row = self.rows[attr_id]
            item = Adw.ActionRow(title=_(row.setting["label"]))
            values = Gtk.Box(spacing=8)
            # Columns of the same width line up from row to row; long values
            # (paddle mode) wrap within theirs.
            chars = 10 if self._narrow else 17
            before = row.format(old) if old is not None else "—"
            for text, xalign in ((before, 1), (row.format(new), 0)):
                values.append(Gtk.Label(label=text, xalign=xalign, wrap=True,
                                        width_chars=chars, max_width_chars=chars,
                                        css_classes=["numeric"]))
            values.insert_child_after(Gtk.Label(label="→", css_classes=["dim-label"]),
                                      values.get_first_child())
            values.get_last_child().add_css_class("heading")
            item.add_suffix(values)
            listbox.append(item)
        scroll = Gtk.ScrolledWindow(child=listbox, propagate_natural_height=True,
                                    max_content_height=420,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)
        if not self._narrow:
            scroll.set_size_request(560, -1)
        return scroll

    def _ask_preset_name(self):
        """Save as a new preset: a name and, if wanted, a folder; the folder
        of the active preset is suggested, for a variant of it."""
        entry = Adw.EntryRow(title=_("Name"), activates_default=True)
        folder = self._folder_entry(
            config.preset_folder(self.active_preset)
            if self.active_preset is not None else None)
        return self._name_dialog(
            _("Save as Preset"), _("Saves all current settings under this name."),
            [entry, folder], _("Save"),
            lambda: self._save_preset(entry.get_text().strip(), folder.get_text()),
            entry, _("Enter a name for the preset."),
            self._suggestion_list(folder, _("Pick a Folder")))

    def _save_preset(self, name, folder=None):
        """folder: the one entered. A preset of that name is replaced and
        moves there; with none entered it stays in its folder."""
        if not name:
            return                          # the dialog asks for one
        path = config.preset_path(name)
        folder = config.existing_folder(folder)
        if path.exists():
            self._confirm_overwrite(path, new_name=name,
                                    folder=folder or config.KEEP)
            return
        # What the tiles show may be stale or incomplete: a preset made of
        # it would be none of the wheelbase's
        snapshot = self._save_snapshot()
        if snapshot is None:
            self._unsaved_now()
            return
        # A new file only: one there by now (made meanwhile) is no conflict
        # to overwrite without asking
        if self._write_preset(path, name, snapshot[0], config.NEW_PRESET, folder):
            self._notify(_("Preset “{name}” saved").format(name=short(name))
                         + self._unkept_note())

    # -- folders ---------------------------------------------------------------
    def _name_dialog(self, title, body, rows, action, done, name_row=None,
                     message=None, suggestions=None):
        """A dialog to enter names: Cancel and the action in the header bar,
        the rows below with body as description, then suggestions.

        name_row must not be empty: until it has a name the action is off,
        and once emptied it turns red with message below it, as the
        SteamGridDB key does. done() is called on the action."""
        dialog = Adw.Dialog(title=title, content_width=440)
        header, ok = layout.dialog_header(dialog, action)
        dialog.ok_button = ok                   # for the tests
        dialog.set_default_widget(ok)

        # The fields stay in place; only a long list of suggestions scrolls
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                         margin_top=12, margin_bottom=18, margin_start=18,
                         margin_end=18)
        about = Gtk.Label(label=body, wrap=True, xalign=0)
        about.add_css_class("dim-label")
        column.append(about)
        fields = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        fields.add_css_class("boxed-list")
        for row in rows:
            fields.append(row)
        near = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        near.append(fields)
        column.append(near)
        if name_row is not None:
            # Its place is kept while hidden, so nothing moves when it shows
            hint = Gtk.Label(label=message, wrap=True, xalign=0, opacity=0,
                             margin_start=12)
            hint.add_css_class("error")
            hint.add_css_class("caption")
            near.append(hint)

            def changed(*_args):
                empty = not name_row.get_text().strip()
                ok.set_sensitive(not empty)
                hint.set_opacity(1 if empty else 0)
                if empty:
                    name_row.add_css_class("error")
                else:
                    name_row.remove_css_class("error")

            ok.set_sensitive(bool(name_row.get_text().strip()))
            while_open(dialog, name_row, "changed", changed)
        if suggestions is not None:
            column.append(suggestions)

        def on_ok(_button):
            dialog.close()
            done()

        while_open(dialog, ok, "clicked", on_ok)
        view = Adw.ToolbarView(content=column)
        view.add_top_bar(header)
        dialog.set_child(view)
        dialog.present(self)
        (name_row or rows[0]).grab_focus()
        return dialog

    @staticmethod
    def _folder_entry(folder):
        return Adw.EntryRow(title=_("Folder (optional)"), text=folder or "",
                            activates_default=True)

    def _folder_suggestions(self, games_only=False):
        """[(name, "folder" or "game")] to pick for a folder: the folders
        there are, then the games without a folder of their name."""
        folders = config.list_folders()
        found = [] if games_only else [(f, "folder") for f in folders]
        seen = {f.casefold() for f in folders}
        for game in getattr(self.games_page, "games", []):
            name = config.clean_folder(game.get("name"))
            if name and name.casefold() not in seen:
                seen.add(name.casefold())
                found.append((name, "game"))
        return found

    def _suggestion_list(self, entry, title, games_only=False):
        """Rows below the fields: a click puts the name into entry; the one
        entered is checked. None if there is nothing to suggest."""
        found = self._folder_suggestions(games_only)
        if not found:
            return None
        heading = Gtk.Label(label=title, xalign=0, margin_top=6)
        heading.add_css_class("heading")
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        rows.add_css_class("boxed-list")
        checks = []
        for name, kind in found:
            row = cap_row(Adw.ActionRow(title=name, activatable=True,
                                        use_markup=False))
            row.add_prefix(Gtk.Image.new_from_icon_name(
                "folder-symbolic" if kind == "folder"
                else "applications-games-symbolic"))
            check = Gtk.Image.new_from_icon_name("object-select-symbolic")
            row.add_suffix(check)
            checks.append((name, check))
            row.connect("activated", lambda r, n=name: (
                entry.set_text(n), entry.grab_focus(), entry.set_position(-1)))
            rows.append(row)

        def mark(entry):                # not held by it, see handlers.py
            text = entry.get_text().strip().casefold()
            for name, check in checks:
                check.set_opacity(1 if name.casefold() == text else 0)

        entry.connect("changed", mark)
        mark(entry)
        # Up to four rows as they are; more scroll in here, with half a
        # row showing that there are more
        scroll = Gtk.ScrolledWindow(child=rows, propagate_natural_height=True,
                                    max_content_height=4 * 56 + 36,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.set_overflow(Gtk.Overflow.HIDDEN)    # keep the round corners
        scroll.add_css_class("suggestions")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(heading)
        box.append(scroll)
        return box

    def _ask_new_folder(self, path=None):
        """Make a folder; path: a preset dropped on "New Folder", put in it."""
        name = self._preset_name(path) if path is not None else None
        entry = self._folder_entry(None)
        entry.set_title(_("Name"))
        return self._name_dialog(
            _("New Folder"),
            _("“{name}” is put into it.").format(name=short(name)) if name else
            _("A folder groups presets here and in the menus, e.g. several "
              "for one game. Drag presets onto it."),
            [entry], _("Create"),
            lambda: self._new_folder(entry.get_text(), path, name),
            entry, _("Enter a name for the folder."),
            self._suggestion_list(entry, _("From Your Games"), games_only=True))

    def _new_folder(self, folder, path=None, name=None):
        folder = config.clean_folder(folder)
        if folder is None:
            return                          # the dialog asks for one
        if path is not None:
            self._set_preset_folder(path, name, folder)
            return
        existed = folder.casefold() in {f.casefold() for f in config.list_folders()}
        try:
            # Empty, it is only kept in app.json: made only if written there
            folder = config.add_folder(folder, strict=True)
        except config.SettingsFileError as e:
            self._folders_not_saved(e)
            return
        log.info("Folder %r made", folder)
        self._presets_changed()
        self._notify((_("Folder “{folder}” already exists") if existed else
                      _("Folder “{folder}” made")).format(folder=short(folder)))

    def _ask_delete_folder(self, folder, count):
        """Delete a folder, keeping its presets or with them. Asks only if
        it holds some."""
        if not count:
            self._forget_empty_preset_folder(folder)
            return
        paths = tuple(p for _n, p in dict(config.list_presets_by_folder(
            empty=True)).get(folder, []))
        if not paths:
            self._forget_empty_preset_folder(folder)
            return
        references, selection_error = None, None
        try:
            references = {path: trash.observe_preset(path) for path in paths}
        except (trash.Error, OSError, ValueError, MemoryError) as e:
            selection_error = e
        files = {p.name for p in paths}
        body = _("Presets in it: {n}. Keep them, shown without a folder, or "
                 "delete them too? Deleted presets go to the trash.").format(n=len(paths))
        body += self._games_note(files)
        dialog = Adw.AlertDialog(
            heading=_("Delete Folder “{folder}”?").format(folder=short(folder)),
            body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("keep", _("Keep Presets"))
        dialog.add_response("all", _("Delete with Presets"))
        dialog.set_default_response("keep")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("all", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(d, response):
            if response == "keep":
                self._delete_folder(folder)
            elif response == "all":
                if selection_error is not None:
                    self._error(_("Could not delete preset"), str(selection_error))
                    self._presets_changed()
                    self._trash_changed()
                else:
                    self._delete_presets(paths, folder=folder, references=references)

        dialog.connect("response", on_response)
        dialog.present(self)

    def _forget_empty_preset_folder(self, folder):
        try:
            removed = config.forget_empty_preset_folder(folder)
        except config.SettingsFileError as e:
            self._folders_not_saved(e)
            return
        except (OSError, ValueError, MemoryError) as e:
            self._presets_changed()
            self._error(_("Could not delete folder"), str(e))
            return
        self._presets_changed()
        if removed:
            self._notify(_("Folder “{folder}” deleted").format(folder=short(folder)))
        else:
            self._notify(_("The folder “{folder}” is kept. It may still contain presets.").format(
                folder=short(folder)))

    def _folders_not_saved(self, e):
        """A folder step stopped before anything changed: the folders kept
        (app.json) can't be written (config.SettingsFileError e, told by
        config once per state as well)."""
        log.info("Folders not changed: %s", e)
        self._presets_changed()
        self._notify(_("Not saved: {file} couldn't be written. Nothing was "
                       "changed.").format(file=config.APP_SETTINGS_FILE.name))

    def _unkept_note(self):
        """For the message of a preset saved or moved into a folder: that
        the folder couldn't be added to the folders kept (app.json can't be
        used or written), so it shows only while a preset is in it; "" if
        it was. Forgotten once asked."""
        unkept, self._folder_unkept = getattr(self, "_folder_unkept", False), False
        if not unkept:
            return ""
        return " · " + _("Its folder shows only while a preset is in it: {file} "
                         "couldn't be written.").format(
                             file=config.APP_SETTINGS_FILE.name)

    def _delete_folder(self, folder):
        try:
            moved = config.delete_folder(folder)
        except config.FolderChangeIncomplete as e:
            self._folder_change_incomplete(e)
            return
        except config.SettingsFileError as e:
            self._folders_not_saved(e)
            return
        except (OSError, ValueError) as e:
            self._error(_("Could not delete folder"), str(e))
            self._presets_changed()
            return
        log.info("Folder %r deleted, %d presets taken out", folder, moved)
        self._presets_changed()
        self._notify(_("Folder “{folder}” deleted").format(folder=short(folder)))

    def _set_preset_folder(self, path, name, folder):
        folder = config.existing_folder(folder)
        if folder == config.preset_folder(path):
            return
        try:
            kept = config.set_preset_folder(path, folder)
        except (OSError, ValueError) as e:
            self._error(_("Could not move preset"), str(e))
            self._presets_changed()
            return
        log.info("Preset %s moved to folder %r", pathlib.Path(path).name, folder)
        self._folder_unkept = not kept
        self._presets_changed()
        self._notify((_("“{name}” moved to “{folder}”").format(
            name=short(name), folder=short(folder)) if folder else
            _("“{name}” is in no folder now").format(name=short(name)))
            + self._unkept_note())

    def _ask_rename_folder(self, folder):
        entry = Adw.EntryRow(title=_("Name"), text=folder, activates_default=True)
        dialog = self._name_dialog(
            _("Rename Folder “{folder}”").format(folder=short(folder)),
            _("With the name of another folder, both become one. Left empty, "
              "the presets are taken out of the folder."),
            [entry], _("Rename"), lambda: self._rename_folder(folder, entry.get_text()))
        entry.select_region(0, -1)
        return dialog

    def _rename_folder(self, old, new):
        new = config.existing_folder(new, besides=old)
        if new == old:
            return
        was, now = config.folder_key(old), config.folder_key(new)
        joined = now in {config.folder_key(f) for f in config.list_folders()}
        try:
            moved = config.rename_folder(old, new)
        except config.FolderChangeIncomplete as e:
            self._folder_change_incomplete(e)
            return
        except config.SettingsFileError as e:
            self._folders_not_saved(e)      # before any preset moved
            return
        except (OSError, ValueError) as e:
            self._error(_("Could not rename folder"), str(e))
            self._presets_changed()
            return
        log.info("Folder %r renamed to %r (%d presets)", old, new, moved)
        if was in self._closed_folders and now is not None and not joined:
            # Stays closed; joined with another, it is as that one is
            self._closed_folders.add(now)
            self._closed_folders.discard(was)
            config.save_closed_folders(self._closed_folders)
        self._presets_changed()
        self._notify(_("Folder “{old}” renamed to “{new}”").format(
                         old=short(old), new=short(new)) if new else
                     _("Presets taken out of folder “{old}”").format(old=short(old)))

    def _folder_change_incomplete(self, error):
        self._presets_changed()
        body = _("The folder list was saved. Presets moved: {moved} of {total}.")
        body = body.format(moved=error.moved, total=error.total)
        self._error(_("Folder change incomplete"), f"{body}\n\n{error}")

    def _save_conflict(self, why):
        """Saving stopped: the file or the settings to save aren't what it
        was started with (why, for the log). Nothing was written."""
        log.info("Preset not saved: %s", why)
        self._error(_("Could not save preset"),
                    _("The settings or the preset file have changed since saving "
                      "was started. Nothing was saved. Please review them and try "
                      "again."))

    def _write_preset(self, path, name, values, expected, folder=config.KEEP):
        """Save values (the settings collected when saving was started) into
        the preset path, keeping what else its file holds
        (config.update_preset()); expected: config.NEW_PRESET or the bytes
        the file was read as then. Once written, the preset is the active
        one, with the values its file holds now as far as they count here
        (_applicable()), also those not shown here: what it is known to be
        stays only if they are the ones it held, every one the same
        (_saved_state()). Returns False after an error, shown, with nothing
        written and nothing of the active preset changed."""
        try:
            data = config.update_preset(path, name, values, expected, folder)
        except config.PresetConflict as e:
            self._save_conflict(str(e))
            return False
        except (OSError, ValueError) as e:
            self._error(_("Could not save preset"), str(e))
            return False
        if not data.folder_kept:
            self._folder_unkept = True      # told with the message of saving
        stored = self._applicable(data["values"])
        self._preset_file_written(path, stored, tuple(a for a in data["values"] if a not in stored))
        self._set_active_preset(path, stored, *self._saved_state(path, stored))
        return True

    def _saved_state(self, path, values):
        """(state, adjusted) of the preset path once values are stored in
        it: as before if it is the active preset and they are the values it
        held, every one the same; else saved (without a wheelbase: loaded
        offline), as storing applies nothing."""
        if (pathlib.Path(path) == self.active_preset
                and dict(values) == self.active_values):
            return self.preset_state, dict(self.preset_adjusted)
        # What it keeps though the wheelbase didn't take it is no change
        kept = ({a: v for a, v in self.preset_adjusted.items()
                 if values.get(a) == v[0] and self._kept_by_preset(a)}
                if pathlib.Path(path) == self.active_preset else {})
        return (SAVED_STATE if self.device_path else OFFLINE_STATE), kept

    def _without_not_taken(self, path, values):
        """values to save into the preset path, without those it keeps: of
        the active preset, a value the wheelbase didn't take, while the tile
        shows what it had then. It may be taken with other hardware."""
        if pathlib.Path(path) != self.active_preset:
            return values
        return {a: v for a, v in values.items()
                if not self._kept_by_preset(a) or v != self.preset_adjusted[a][1]}

    def _kept_by_preset(self, attr_id):
        """Whether the active preset holds a value for attr_id that the
        wheelbase didn't take when it was applied."""
        asked, _shown = self.preset_adjusted.get(attr_id, (None, None))
        return (asked is not None and asked == self.active_values.get(attr_id)
                and any(a == attr_id and self._auto_as_0(a, v) == asked
                        for a, v in self.answers.refused))

    def _confirm_overwrite(self, path, new_name=None, folder=config.KEEP):
        """Ask before saving the current settings into a preset file,
        showing what changes in it; what else it holds stays. folder: where
        it goes, as at config.write_preset. The file as read now and the
        settings collected now are what is saved, once confirmed
        (_overwrite_preset()), bound to the wheelbase as it was read then
        (_save_snapshot()): another device, slot or tuning menu by the time
        of the answer saves nothing, however equal the values; a file that
        can't be read as a preset is left as it is, and told so."""
        path = pathlib.Path(path)
        loaded = self._load_preset(config.read_preset_file, path)
        if loaded is None:
            return
        raw, data = loaded
        name = data.get("name")
        name = new_name or (name if isinstance(name, str) else path.stem)
        stored = data.get("values", {})
        snapshot = self._save_snapshot()
        if snapshot is None:
            self._unsaved_now()
            return
        values, token = self._without_not_taken(path, snapshot[0]), snapshot[1]
        diff = changes(self._applicable(stored), values)
        body = (_("Settings that change:") if diff else
                _("The preset already matches the current settings."))
        if any(k not in values for k in stored):
            kept = _("Settings that are unavailable here will be kept in the "
                     "destination preset.")
            body = f"{kept}\n\n{body}" if diff else f"{body}\n\n{kept}"
        dialog = Adw.AlertDialog(
            heading=_("Overwrite “{name}”?").format(name=short(name)), body=body)
        if diff:
            self._show_changes(dialog, diff)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("overwrite", _("Overwrite"))
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("overwrite",
                                       Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", lambda d, r: self._overwrite_preset(
            path, name, values, raw, folder, token) if r == "overwrite" else None)
        dialog.present(self)

    def confirm_quit(self, quit_now):
        """Call quit_now(), but first offer to save unsaved changes of the
        active preset. The wheelbase keeps its settings either way."""
        if self._shut_down or not self._unsaved_preset_changes():
            if self._save_dialog is None:
                quit_now()
            return
        if self._in_background:
            self.show_again()               # also reads the wheelbase again
        self._ask_save_changes(
            quit_now, "quit",
            _("These settings differ from the preset. The wheelbase "
              "keeps them either way."))

    def _ask_apply_preset(self, path, bound=None, asked=False):
        """Apply a preset chosen by the user; first offer to save unsaved
        changes of the active preset, applying would lose them. Bound to
        the wheelbase as it is now, when the user chose it here; bound:
        what it was bound to at a click in the tray menu (apply_from_tray()).
        Applied after the dialog only if it is still so (_apply_preset());
        never bound anew. asked: the unsaved changes were just asked about,
        nothing to offer any more."""
        if self._tuning_edits_blocked():
            self._preset_blocked(path)
            return
        path = pathlib.Path(path)
        name = self._preset_name(path)
        if bound is None:
            bound = self._capture_values()
        then = lambda: self._apply_preset(path, bound=bound)
        if asked:
            then()
            return
        self._ask_save_changes(
            then, f"apply {path.name}",
            _("These settings differ from the preset. Then “{name}” is "
              "applied.").format(name=short(name)))

    def _ask_save_changes(self, then, what, body):
        """Offer to save unsaved changes of the active preset into it,
        then call then(). Calls it right away without such changes."""
        if self._save_dialog is not None:
            return                          # already asking
        diff = self._unsaved_preset_changes()
        if not diff:
            then()
            return
        path, name = self.active_preset, self._active_name()
        # What is saved, once asked for: these settings into the preset as
        # it is known now (_save_active_changes())
        basis, snapshot = dict(self.active_values), self._save_snapshot()
        dialog = Adw.AlertDialog(
            heading=_("Save Changes to “{name}”?").format(name=short(name)), body=body)
        self._show_changes(dialog, diff)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("discard", _("Don't Save"))
        dialog.add_response("save", _("Save"))
        dialog.set_close_response("cancel")
        dialog.set_default_response("save")
        dialog.set_response_appearance("discard",
                                       Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)

        def on_response(d, response):
            self._save_dialog = None
            log.info("Unsaved changes to preset %s before %s: %s",
                     path.name, what, response)
            if response == "save" and not self._save_active_changes(
                    path, name, basis, snapshot):
                return                      # the error is shown
            if response in ("save", "discard"):
                then()

        dialog.connect("response", on_response)
        self._save_dialog = dialog
        dialog.present(self)

    def _save_active_changes(self, path, name, basis, snapshot):
        """Save the settings collected when asked (snapshot, with the
        context they were read in, _save_snapshot(); None if they couldn't
        be told to be the wheelbase's) into the active preset path, as
        _ask_save_changes() offered: only if it still is the active preset
        with the values basis it had then, the wheelbase is still in that
        context and the settings are still values, and its file still holds
        basis, as far as its values count here (_applicable(); other
        entries and fields may have changed, they stay). Returns False
        after an error, shown, nothing written."""
        now = self._save_snapshot()
        if snapshot is None or now is None:
            self._unsaved_now()
            return False
        values = self._without_not_taken(path, snapshot[0])
        if (self.active_preset != path or self.active_values != basis
                or now != snapshot):
            self._save_conflict("the active preset or its settings changed")
            return False
        try:
            raw, data = config.read_preset_file(path)
        except FileNotFoundError:
            self._save_conflict(f"{path.name} is gone")
            return False
        except (OSError, ValueError) as e:
            self._error(_("Could not save preset"), str(e))
            return False
        if self._applicable(data.get("values", {})) != basis:
            self._save_conflict(f"{path.name} holds other values")
            return False
        return self._write_preset(path, name, values, raw)

    def _update_active_preset(self):
        """Save to the active preset, after showing what changes in it."""
        if self.active_preset is not None:
            self._confirm_overwrite(self.active_preset)

    def _overwrite_preset(self, path, name, values, expected, folder=config.KEEP,
                          token=None):
        """Save values into a preset as _confirm_overwrite() showed it:
        values the settings collected then, expected the bytes its file
        was read as then, token the context they were read in. Only if the
        wheelbase is still in that context (read again now), the settings
        are still values and the file still holds expected; offer undo,
        which puts back exactly expected."""
        snapshot = self._save_snapshot()
        if (snapshot is None or snapshot[1] != token
                or self._without_not_taken(path, snapshot[0]) != values):
            self._save_conflict("the settings or the state of the wheelbase "
                                "changed while asking")
            return
        try:
            old_values = self._applicable(
                config.parse_preset(expected, path.name).get("values", {}))
        except ValueError as e:         # read as a preset before: not to come
            self._error(_("Could not save preset"), str(e))
            return
        if not self._write_preset(path, name, values, expected, folder):
            return
        def undo():
            try:
                safe_files.write_file(path, expected)
            except OSError as e:
                self._error(_("Could not save preset"), str(e))
                return
            self._preset_file_written(path, old_values)
            self._set_active_preset(path, old_values)

        self._notify(_("Preset “{name}” saved").format(name=short(name))
                     + self._unkept_note(), _("Undo"), undo)

    # -- sharing ---------------------------------------------------------------
    def _shared(self, path):
        """(name, values, folder) of a preset to share, or None after an
        error."""
        path = pathlib.Path(path)
        loaded = self._load_preset(self._read_preset, path)
        return None if loaded is None else (*loaded, config.preset_folder(path))

    def _copy_preset(self, path, as_json):
        shared = self._shared(path)
        if shared is None:
            return
        name, values, folder = shared
        if as_json:
            text = sharing.preset_json(name, values, folder)
            message = _("Preset “{name}” copied as JSON")
        else:
            text = sharing.preset_text(name, values, folder)
            message = _("Preset “{name}” copied as text")
        self.get_clipboard().set(text)
        log.info("Preset %s copied as %s", pathlib.Path(path).name,
                 "JSON" if as_json else "text")
        self._notify(message.format(name=short(name)))

    @staticmethod
    def _preset_dialog(title, **props):
        """A file dialog for shared presets."""
        return files.file_dialog(title, _("Presets (JSON or text)"),
                                 ("*.json", "*.txt"), **props)

    def _export_preset(self, path):
        shared = self._shared(path)
        if shared is None:
            return
        name, values, folder = shared
        dialog = self._preset_dialog(_("Save Preset as File"),
                                     initial_name=pathlib.Path(path).name)

        def chosen(d, result):
            dest = files.chosen_path(d.save_finish, result)
            if dest is None:
                return                          # cancelled
            try:
                safe_files.write_file(pathlib.Path(dest),
                                  sharing.preset_json(name, values, folder))
            except OSError as e:
                self._error(_("Could not save preset"), str(e))
                return
            log.info("Preset %s saved as file", pathlib.Path(path).name)
            self._notify(_("Preset “{name}” saved as file").format(name=short(name)),
                         _("Show Folder"), lambda: files.show_in_folder(self, dest))

        dialog.save(self, None, chosen)

    def _ask_import_preset(self):
        dialog = self._preset_dialog(_("Import Presets"))

        def chosen(d, result):
            source = files.chosen_path(d.open_finish, result)
            if source is None:
                return                          # cancelled
            source = pathlib.Path(source)
            try:
                if source.stat().st_size > sharing.MAX_SIZE:
                    raise sharing.Error(_("This is too long to hold presets."))
                text = source.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                self._not_a_preset(_("The file holds no text."))
                return
            except sharing.Error as e:
                self._not_a_preset(str(e))
                return
            except OSError as e:
                self._error(_("Could not load preset"), str(e))
                return
            self._import_text(text, source.stem)

        dialog.open(self, None, chosen)

    def _ask_paste_preset(self, text=None, fallback_name=""):
        """A text field to paste shared presets into, e.g. a whole forum
        thread. Below it, every preset found, with its values and a check
        box; only the checked settings of the checked ones are added.

        Not an Adw.AlertDialog: all of that is a window handle, so a double
        click to select a word would maximize the window."""
        # Big: a pasted thread and the presets found in it should be easy
        # to read. Libadwaita makes it smaller in a small window.
        dialog = self.fit_dialog(Adw.Dialog(title=_("Paste Presets")))
        header, add = layout.dialog_header(dialog, _("Add Preset"))

        intro = Gtk.Label(
            label=_("Paste shared presets here, as text or JSON, also a whole "
                    "forum thread. Understeer finds every preset in it and "
                    "takes only their settings, nothing else."),
            xalign=0, wrap=True)
        view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, monospace=True,
                            top_margin=8, bottom_margin=8, left_margin=8,
                            right_margin=8, accepts_tab=False)
        scroll = Gtk.ScrolledWindow(child=view, min_content_height=200,
                                    vexpand=True,
                                    hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.add_css_class("card")
        scroll.set_overflow(Gtk.Overflow.HIDDEN)    # round corners
        status = Gtk.Label(xalign=0, wrap=True)
        found_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE,
                                 valign=Gtk.Align.START)
        found_list.add_css_class("boxed-list")
        found_scroll = Gtk.ScrolledWindow(
            child=found_list, min_content_height=200, vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER, visible=False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                      margin_top=12, margin_bottom=18, margin_start=18,
                      margin_end=18)
        for w in (intro, scroll, status, found_scroll):
            box.append(w)
        toolbar = Adw.ToolbarView(content=box)
        toolbar.add_top_bar(header)
        dialog.set_child(toolbar)
        buffer = view.get_buffer()
        checks = []                 # [(sharing.Found, Gtk.CheckButton)]
        timer = [0]

        def pasted_text():
            return buffer.get_text(buffer.get_start_iter(),
                                   buffer.get_end_iter(), False)

        def update_add(*_args):
            n = sum(c.get_active() for _f, c in checks)
            add.set_label(_("Add Preset") if len(checks) == 1
                          else _("Add ({n})").format(n=n))
            add.set_sensitive(n > 0)

        def scan():
            timer[0] = 0
            found_list.remove_all()
            checks.clear()
            pasted = pasted_text()
            if not pasted.strip():
                status.set_label("")
                status.set_css_classes([])
            else:
                try:
                    result = sharing.find_presets(pasted, fallback_name)
                except sharing.Error as e:
                    status.set_label(str(e))
                    status.set_css_classes(["error"])
                else:
                    status.set_label(self._found_text(result))
                    status.set_css_classes(["dim-label"])
                    for found in result.presets:
                        row, check = self._found_row(found, result.presets)
                        while_open(dialog, check, "toggled", update_add)
                        checks.append((found, check))
                        found_list.append(row)
            # The text field gets the room the list doesn't need
            found_scroll.set_visible(bool(checks))
            scroll.set_vexpand(not checks)
            update_add()
            return GLib.SOURCE_REMOVE

        def changed(*_args):
            if timer[0]:
                GLib.source_remove(timer[0])
                timer[0] = 0
            if buffer.get_char_count() < 20000:
                scan()                      # small: right away
            else:
                timer[0] = GLib.timeout_add(300, scan)

        def from_clipboard(clipboard, result):
            try:
                pasted = clipboard.read_text_finish(result)
            except GLib.Error:
                return
            # Only presets: other text on the clipboard stays private.
            if pasted and not pasted_text():
                try:
                    sharing.find_presets(pasted)
                except sharing.Error:
                    return
                buffer.set_text(pasted)

        def on_add(_button):
            if timer[0]:
                GLib.source_remove(timer[0])
                scan()
            chosen = [f for f, c in checks if c.get_active()]
            dialog.close()
            self._import_presets(chosen)

        def closed(*_args):
            if timer[0]:
                GLib.source_remove(timer[0])
                timer[0] = 0

        while_open(dialog, buffer, "changed", changed)
        while_open(dialog, add, "clicked", on_add)
        dialog.connect("closed", closed)
        if text:
            buffer.set_text(text)
        else:
            scan()
            self.get_clipboard().read_text_async(None, from_clipboard)
        dialog.present(self)
        view.grab_focus()

    @staticmethod
    def _found_text(result):
        parts = [_("Presets found: {n}").format(n=len(result.presets))]
        if result.skipped:
            parts.append(_("skipped without known settings: {n}").format(
                n=result.skipped))
        if result.cut:
            parts.append(_("only the first {max} are taken").format(
                max=sharing.MAX_PRESETS))
        return " · ".join(parts)

    def _found_row(self, found, all_found):
        """A row for a preset found: check box, name, its values to unfold."""
        subtitle = _("Settings: {n}").format(n=len(found.values))
        if sum(f.name == found.name for f in all_found) > 1:
            subtitle = _("Version {n}").format(n=found.version) + " · " + subtitle
        if found.folder:
            subtitle = _("Folder: {folder}").format(folder=short(found.folder)) + \
                " · " + subtitle
        row = cap_row(Adw.ExpanderRow(title=found.name, subtitle=subtitle))
        row.set_use_markup(False)           # names come from others
        check = Gtk.CheckButton(active=True, valign=Gtk.Align.CENTER,
                                tooltip_text=_("Add this preset"))
        row.add_prefix(check)
        for setting in SETTINGS:
            if setting["id"] in found.values:
                item = Adw.ActionRow(title=_(setting["label"]))
                item.add_suffix(Gtk.Label(
                    label=format_value(setting, found.values[setting["id"]]),
                    css_classes=["numeric"]))
                row.add_row(item)
        return row, check

    def _not_a_preset(self, reason):
        log.info("Not a preset: %s", reason)
        dialog = Adw.AlertDialog(heading=_("No Preset Found"), body=reason)
        dialog.add_response("ok", _("OK"))
        dialog.present(self)

    def _import_text(self, text, fallback_name=""):
        """Add the presets in a shared text or file: one right away (asking
        first if its name is taken), more to choose from."""
        try:
            result = sharing.find_presets(text, fallback_name)
        except sharing.Error as e:
            self._not_a_preset(str(e))
            return
        if len(result.presets) == 1 and not result.skipped:
            self._import_presets(result.presets)
        else:                           # choose which ones
            self._ask_paste_preset(text, fallback_name)

    def _import_presets(self, found, added=None, done=None):
        """Add presets found, one after another; for a name already taken,
        ask whether to replace it or keep both. done(added): called at the
        end with [(path, name)] of those added, instead of telling so."""
        added = [] if added is None else added
        if not found:
            (done or self._imported)(added)
            return
        first, rest = found[0], found[1:]
        name = first.name
        values = {a: v for a, v in first.values.items() if a in self.rows}
        path = config.preset_path(name)

        def add(path, name):
            if self._write_imported(path, name, values, first.folder):
                added.append((path, name))

        if not path.exists():
            add(path, name)
            self._import_presets(rest, added, done)
            return
        try:
            _n, stored = self._read_preset(path)
        except (OSError, ValueError):
            stored = {}
        same = stored == values
        diff = changes(stored, values)
        if same:
            body = _("Your preset already has the same settings. Replace it "
                     "anyway, or keep both?")
        elif diff:
            body = _("Replace your preset, or keep both? The shared preset "
                     "has these settings:")
        else:
            body = _("Replace your preset, or keep both?")
        dialog = Adw.AlertDialog(
            heading=_("“{name}” Already Exists").format(name=short(name)), body=body)
        if diff:
            self._show_changes(dialog, diff)
        dialog.add_response("cancel", _("Skip") if rest else _("Cancel"))
        dialog.add_response("keep", _("Keep Both"))
        dialog.add_response("replace", _("Replace"))
        dialog.set_response_appearance("replace",
                                       Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.set_default_response("keep")

        def on_response(d, response):
            if response == "replace":
                add(path, name)
            elif response == "keep":
                new = free_name(
                    name, lambda n: config.preset_path(n).exists())
                add(config.preset_path(new), new)
            self._import_presets(rest, added, done)

        dialog.connect("response", on_response)
        dialog.present(self)

    def _write_imported(self, path, name, values, folder=None):
        """folder: the shared one; without, a replaced preset keeps its own."""
        try:
            if not config.write_preset(path, name, values,
                                       config.existing_folder(folder)
                                       if folder else config.KEEP):
                self._folder_unkept = True  # told with the message of importing
        except OSError as e:
            self._error(_("Could not save preset"), str(e))
            return False
        log.info("Preset %r imported as %s: %s", name, path.name,
                 " ".join(f"{a}={v}" for a, v in values.items()))
        self._preset_values_replaced(path, values)
        return True

    def _preset_values_replaced(self, path, values, ignored=None):
        """The preset path was given other values in its file, not taken from
        the settings shown (imported, an earlier version): if it is the
        active one, the tiles compare to those now. ignored: as at
        _preset_file_written(). Nothing is written to the wheelbase."""
        self._preset_file_written(path, values, ignored)
        if self.active_preset == path:
            # Other values in it: not what was applied, if it was
            self.preset_state, self.preset_adjusted = self._saved_state(path, values)
            ctx = self._pending_preset
            if ctx is not None and dict(values) != dict(ctx.values):
                self._pending_preset = None     # not what waits for Apply
            self.active_values = dict(values)

    def _imported(self, added):
        if not added:
            return
        self._presets_changed()
        if len(added) == 1:
            path, name = added[0]
            self._notify(_("Preset “{name}” imported").format(name=short(name))
                         + self._unkept_note(),
                         _("Apply"), lambda: self._ask_apply_preset(path))
        else:
            self._notify(_("Presets imported: {n}").format(n=len(added))
                         + self._unkept_note())

    def _ask_rename_preset(self, path, name):
        entry = Adw.EntryRow(title=_("Name"), text=name, activates_default=True)
        dialog = self._name_dialog(
            _("Rename Preset"), _("Games that use this preset keep it."),
            [entry], _("Rename"),
            lambda: self._rename_preset(path, name, entry.get_text().strip()),
            entry, _("Enter a name for the preset."))
        entry.select_region(0, -1)
        return dialog

    def _rename_preset(self, path, old_name, new_name):
        """Rename a preset (config.rename_preset()). Told as renamed only
        once all is done; else what is known of its files, which the lists
        show as they are then. Any toast shown before goes, with its Undo:
        that may be of a file changed since."""
        path = pathlib.Path(path)
        if not new_name or new_name == old_name:
            return
        heading = _("Could not rename preset")
        try:
            new_path = config.rename_preset(path, new_name)
        except FileExistsError:
            self._drop_toast()
            self._error(_("Name Already Used"),
                        _("Another preset is already called “{name}”.").format(
                            name=new_name))
            return
        except config.PresetRenameIncomplete as e:
            self._rename_incomplete(path, old_name, new_name, e)
            return
        except config.PresetConflict as e:
            log.info("Preset %s not renamed: %s", path.name, e)
            self._rename_failed(path, heading, _(
                "The preset file or the list of games changed while renaming. "
                "Please review them and try again."),
                changed=getattr(e, "preset_changed", False))
            return
        except config.GamesFileError as e:
            self._rename_failed(path, heading, _(
                "The list of games can't be read, so the games that use this "
                "preset can't be updated. Nothing was renamed.\n\n{error}").format(
                    error=e))
            return
        except (OSError, ValueError) as e:
            self._rename_failed(path, heading, str(e))
            return
        log.info("Preset %s renamed to %r (%s)", path.name, new_name, new_path.name)
        self._follow_rename(path, new_path)
        self.games_page.reload()
        self._presets_changed()
        self._notify(_("Preset renamed to “{name}”").format(name=short(new_name)))

    def _drop_toast(self):
        """Take the toast shown away, with its action (e.g. Undo of a save,
        which would write a file that may have changed since)."""
        self._toast_action = None
        if self._toast is not None:
            self._toast.dismiss()

    def _rename_failed(self, path, heading, body, changed=False):
        """Renaming the preset path stopped before anything was changed:
        its file is read again as it is now (_follow_rename(); changed: it
        was seen to be changed meanwhile), the presets shown so, and body
        is told. The games stay as known here: games.json wasn't written,
        and read again it might give less (e.g. none if it can't be read),
        which the games page would save with its next change."""
        self._drop_toast()
        self._follow_rename(path, path, changed)
        self._presets_changed()
        self._error(heading, body)

    def _rename_incomplete(self, path, old_name, new_name, e):
        """Renaming the preset path stopped part way
        (config.PresetRenameIncomplete e): the active preset goes on as the
        new file only if that is the file made and it took the old one's
        place (the games use it now, written and seen so, or the old one is
        gone); else as the old one, as it is now. Each fact told only as
        checked; the games page shows games.json again only once seen as
        written here."""
        self._drop_toast()
        updated = e.games == "updated" and e.games_seen == "as_written"
        follow = e.new_file == "ours" and (updated or e.old_file == "gone")
        if follow:
            self._follow_rename(path, e.new_path)
        else:
            # The old file seen changed meanwhile: not known as the one it
            # was (replaced, maybe); not read at all if it can't be
            self._follow_rename(path, path, e.old_file == "changed",
                                readable=e.old_file in ("kept", "changed"))
        if updated:
            # Written here and seen so: the games as they are now. Else
            # those known here stay (see _rename_failed())
            self.games_page.reload()
        self._presets_changed()
        new, old = short(new_name), short(old_name)
        facts = []
        if e.new_file == "ours":
            facts.append(_("A preset file for “{new}” was made and is kept.").format(
                new=new))
        if e.old_file == "kept":
            facts.append(_("The preset file of “{old}” is kept unchanged.").format(
                old=old))
        if updated:
            facts.append(_("Games that used “{old}” now use “{new}”.").format(
                old=old, new=new))
        elif e.games == "unchanged":
            facts.append(_("No game assignments were changed by this operation."))
        for left in (e.temp_left, e.part_left):
            if left is not None:
                facts.append(_("A temporary file was left behind: {file}").format(
                    file=left.name))
        if e.undone:
            body = _("The preset could not be renamed: {error}\n\nWhat was "
                     "changed for it was undone.").format(error=e.reason)
        elif ("unknown" in (e.new_file, e.old_file) or not e.games_as_expected
              or e.part_unsure or (e.games == "updated" and e.new_file != "ours")):
            body = "\n\n".join([_(
                "The preset could not be renamed completely. Some files or game "
                "assignments may have changed. Please review your presets and "
                "game assignments before trying again.")] + facts)
        else:
            body = "\n\n".join(
                [_("The preset could not be renamed completely: {error}").format(
                    error=e.reason)] + facts
                + [_("Please review your presets and game assignments before "
                     "trying again.")])
        self._error(_("Could not rename preset"), body)

    def _follow_rename(self, old, target, changed=False, readable=True):
        """After renaming the preset old, which goes on as target (the new
        file, or old itself if it stays): what is known of it goes with it,
        as far as its file still holds what it was known for. Its path is
        taken over (active, slots, waiting for Apply, confirmed); then the
        file is read: the same values and the same entries left out, all
        stays; other values, it is saved as it is now (_write_preset());
        other entries left out, it isn't known to be applied or waiting any
        more, nor confirmed. A file that can't be read: none of that is
        known any more. Only for old: no other preset is touched; nothing
        is read from or written to the wheelbase or its display.

        changed: the file was seen to change while renaming: the same
        values don't make it the file it was known as (it may have been
        replaced), so nothing confirmed or waiting goes on with it.
        readable False, or not a regular file (a FIFO would block): it
        isn't read, as if it couldn't be. Entries left out are compared
        only where they are known from then (waiting for Apply, confirmed);
        an active preset known as applied without them can't be told
        apart, and stays as it is with the same values."""
        old, target = pathlib.Path(old), pathlib.Path(target)
        if target != old:
            if self.active_preset == old:
                self.active_preset = target
            self._slot_presets = {k: target if p == old else p
                                  for k, p in self._slot_presets.items()}
            ctx = self._pending_preset
            if ctx is not None and ctx.path == old:
                self._pending_preset = dataclasses.replace(ctx, path=target)
            if self._confirmed_here is not None and self._confirmed_here.path == old:
                self._confirmed_here = dataclasses.replace(self._confirmed_here,
                                                           path=target)
            self._slot_confirmed = {
                k: dataclasses.replace(i, path=target) if i.path == old else i
                for k, i in self._slot_confirmed.items()}
        try:
            if not readable or not target.is_file():
                raise OSError(f"{target.name} isn't a file that can be read")
            name, values, ignored = self._read_preset_parts(target)
        except (OSError, ValueError) as e:
            log.info("Preset %s can't be read after renaming: %s", target.name, e)
            ctx = self._pending_preset
            if ctx is not None and ctx.path == target:
                self._drop_pending_preset("its file can't be read")
            if self._confirmed_here is not None and self._confirmed_here.path == target:
                self._drop_slot_confirmed("its file can't be read")
            self._slot_confirmed = {k: i for k, i in self._slot_confirmed.items()
                                    if i.path != target}
            if self.active_preset == target:
                self.preset_adjusted = {}
                if self.preset_state in (APPLIED_STATE, LIMITED_STATE, PENDING_STATE):
                    self.preset_state = UNCONFIRMED_STATE
            return
        left_out = frozenset(ignored)
        stale = False
        if changed:
            stale = True
            if self._confirmed_here is not None and self._confirmed_here.path == target:
                self._drop_slot_confirmed("its file changed while renaming")
            self._slot_confirmed = {k: i for k, i in self._slot_confirmed.items()
                                    if i.path != target}
        ctx = self._pending_preset
        if ctx is not None and ctx.path == target:
            if changed or frozenset(ctx.ignored) != left_out:
                self._drop_pending_preset("its file changed")
                stale = True
            elif ctx.name != name:
                # The same values under another name: what Apply writes is
                # still what it was placed as (C5-6)
                self._pending_preset = dataclasses.replace(ctx, name=name)
        info = self._confirmed_here
        if info is not None and info.path == target and info.ignored != left_out:
            stale = True
        # The same values under another name: still as confirmed (E9-b)
        self._preset_file_written(target, values, ignored)
        if self.active_preset == target:
            state = (((SAVED_STATE if self.device_path else OFFLINE_STATE), {})
                     if stale else self._saved_state(target, values))
            self._set_active_preset(target, values, *state)

    def _games_using(self, files):
        """Names of the games that use one of these preset files."""
        return [g["name"] for g in getattr(self.games_page, "games", [])
                if g.get("preset") in files]

    def _games_note(self, files):
        """For a delete dialog: which games use one of these preset files,
        or ""."""
        games = self._games_using(files)
        if not games:
            return ""
        return "\n\n" + _("Used by: {games}. Without their preset, these games "
                           "get none applied.").format(games=join_names(games))

    def _forget_preset_associations(self, path, reason):
        if self._preset_check is not None and self._preset_check.path == path:
            self._cancel_preset_check()
        ctx = self._pending_preset
        if ctx is not None and ctx.path == path:
            self._drop_pending_preset(reason)
        if self.active_preset == path:
            self.active_preset, self.active_values = None, {}
            self._pending_preset = None
            self._preset_unwritten = False
            self.preset_state, self.preset_adjusted = None, {}
        self._slot_presets = {k: p for k, p in self._slot_presets.items() if p != path}
        if self._confirmed_here is not None and self._confirmed_here.path == path:
            self._drop_slot_confirmed(reason)
        self._slot_confirmed = {k: i for k, i in self._slot_confirmed.items() if i.path != path}

    def _preset_delete_error(self, result):
        detail = str(result.error)
        if result.state is trash.DeleteState.COPIED:
            detail = _("Original kept at “{source}”. Trash copy at “{entry}”. {detail}").format(
                source=result.path, entry=result.publication.path, detail=detail)
        elif result.state is trash.DeleteState.UNKNOWN:
            if result.source_kept is True:
                detail = _("Original kept at “{source}”. {detail}").format(
                    source=result.path, detail=detail)
            elif result.source_kept is False:
                detail = " ".join((_("No file was found at “{file}”.").format(file=result.path), detail))
            if result.publication is not None:
                detail = _("Check the trash entry at “{entry}”. {detail}").format(
                    entry=result.publication.path, detail=detail)
            detail = _("Could not verify deletion of “{file}”. {detail}").format(
                file=result.path.name, detail=detail)
        self._error(_("Could not delete preset"), detail)

    def _delete_presets(self, paths, folder=None, *, references=None):
        """Delete the selected sources and offer Undo for confirmed removals."""
        paths = tuple(map(pathlib.Path, paths))
        if folder is not None and not config.settings_writable():
            self._folders_not_saved("app.json can't be written")
            return
        if folder is not None and references is None:
            try:
                references = {path: trash.observe_preset(path) for path in paths}
            except (trash.Error, OSError, ValueError, MemoryError) as e:
                self._presets_changed()
                self._trash_changed()
                self._error(_("Could not delete preset"), str(e))
                return

        deleted, failure = [], None
        for path in paths:
            result = trash.put_preset(path, expected=references[path] if references else None,
                                      folder=folder)
            if result.state is not trash.DeleteState.DELETED:
                failure = result
                if result.state is trash.DeleteState.UNKNOWN and result.source_kept is not True:
                    self._forget_preset_associations(path, "preset identity could not be verified")
                break
            deleted.append(result)
            self._forget_preset_associations(path, "deleted")

        folder_removed, folder_error = False, None
        if folder is not None and len(deleted) == len(paths):
            try:
                folder_removed = config.forget_empty_preset_folder(folder)
            except (OSError, ValueError, MemoryError) as e:
                folder_error = e
                log.info("Could not finish deleting folder %r: %s", folder, e)
        self._presets_changed()
        self._trash_changed()
        if failure is not None:
            if not deleted:
                self._drop_message_actions()
            self._preset_delete_error(failure)
        if folder_error is not None:
            self._error(_("Could not delete folder"), _(
                "Presets deleted: {n}. The folder list update failed. {detail}").format(
                    n=len(deleted), detail=folder_error))
        if not deleted:
            return

        if folder_removed:
            text = _("Folder “{folder}” deleted. Presets deleted: {n}").format(
                folder=short(folder), n=len(deleted))
        elif len(deleted) == 1:
            text = _("“{name}” deleted").format(name=short(deleted[0].name))
        else:
            text = _("Presets deleted: {n}").format(n=len(deleted))
        games = self._games_using({result.path.name for result in deleted})
        if games:
            text += " · " + _("Used by: {games}").format(games=join_names(games))
        if folder is not None and not folder_removed and failure is None and folder_error is None:
            text += " · " + _("The folder “{folder}” is kept. It may still contain presets.").format(
                folder=short(folder))
        undo_entries = tuple(result.entry for result in deleted)

        def undo():
            nonlocal undo_entries
            selected, undo_entries = undo_entries, ()
            if selected:
                self._drop_message_actions()
                self._restore_presets(selected)

        self._notify(text, _("Undo"), undo)
