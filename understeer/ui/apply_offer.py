"""Offering a preset not written yet on the desktop, while in the background."""
import secrets
from typing import NamedTuple

from gi.repository import GLib

from .. import config, log as session_log
from ..i18n import _
from .names import short

log = session_log.log

ACTION = "apply-offered"        # of the application, with the token of an offer
KEY = "apply-preset"            # of the notification


class _Offer(NamedTuple):
    """token: a button of an older notification, e.g. in the history of the
    desktop, carries another one and does nothing."""
    token: str
    path: object                # of the preset offered


class ApplyOfferMixin:
    """A preset chosen without a wheelbase isn't written when one gets
    connected, only offered: in a message of the window (_check_plugged()),
    and while the window is closed in a notification with a button."""

    _apply_offer = None         # the one shown on the desktop
    _offline_game = None        # name of the game the preset was applied for

    def _notify_not_written(self):
        """Offer the active preset in the window."""
        self._notify(self._not_written_text(), _("Apply Now"),
                     lambda path=self.active_preset: self._apply_not_written(path))

    def _not_written_text(self):
        return _("Wheelbase connected. Preset “{name}” has not been "
                 "written yet.").format(name=short(self._active_name()))

    def _offer_apply(self):
        """While in the background, offer the active preset on the desktop:
        not one of a game that has ended, nor of any game with their
        notifications switched off. Writes nothing."""
        if not self._in_background or not self._offer_holds(self.active_preset):
            return
        if self._offline_game is not None and not config.get_setting(
                "game_notifications", True):
            return
        self._apply_offer = offer = _Offer(secrets.token_hex(16), self.active_preset)
        log.info("Notification: preset %s can be applied", offer.path.name)
        self._desktop_notify(
            KEY, "Understeer", self._not_written_text(),
            (_("Apply Now"), f"app.{ACTION}", GLib.Variant.new_string(offer.token)))

    def _offer_holds(self, path):
        """Whether path still is the active preset, not written to the
        wheelbase connected, and its game, if it is for one, still runs."""
        if not self._preset_not_written() or self.active_preset != path:
            return False
        return self._offline_game is None or self._offline_game in {
            g["name"] for g in self.games_page.games
            if g["game"] in self._game_watch.running}

    def _check_apply_offer(self):
        """Take the notification back once what it offers doesn't hold."""
        if self._apply_offer is not None and not self._offer_holds(self._apply_offer.path):
            self._drop_apply_offer()

    def _drop_apply_offer(self):
        """Take the notification back; returns the offer, None without one."""
        offer, self._apply_offer = self._apply_offer, None
        app = self.get_application()
        if offer is not None and app is not None:
            app.withdraw_notification(KEY)
        return offer

    def apply_offered(self, token):
        """The button of the notification with token was clicked: apply its
        preset without opening the window, bound to the wheelbase as it is
        now. What became of it is told as for one chosen in the tray menu."""
        if self._apply_offer is None or self._apply_offer.token != token:
            log.info("Click on an old notification, nothing applied")
            return
        offer = self._drop_apply_offer()
        if not self._offer_holds(offer.path):
            log.info("Preset %s not offered any more, not applied", offer.path.name)
            return
        log.info("Preset %s chosen in the notification", offer.path.name)
        if self._save_dialog is not None:
            self.show_again()           # still asks about unsaved changes
        self._ask_apply_preset(offer.path)
