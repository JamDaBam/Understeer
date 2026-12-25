"""What became of applying a preset, without GTK.

A PresetApply holds what is known after applying the values of a preset:
which were asked for, which could not be used, which were written and
what was read back. classify() tells from that what the result is. Nothing
here reads or writes the wheelbase or any file: the window collects the
facts, this only sorts them, so that it can be tested on its own.

The facts are kept apart on purpose: a write that reported success is not
a value read back, a value read back is not what the wheelbase really
does, and a failed write stays failed whatever is read back afterwards.
"""
from collections import namedtuple
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping, Optional, Tuple

# The result of applying a preset, see classify(). Names, not texts.
EMPTY = "empty"                     # the preset holds no settings at all
NOT_KNOWN = "not known"             # only entries this version can't use
NO_DEVICE = "no device"             # no wheelbase: nothing written
NONE_APPLICABLE = "none applicable"  # none of its settings can be used here
                                    # (the driver provides none of them)
PENDING = "pending"                 # waiting for Apply, nothing written yet
CHECKING = "checking"               # accepted writes, awaiting a later read
FAILED = "failed"                   # every write failed or is unconfirmed
PARTLY = "partly"                   # not all failed, but not all as asked for
UNCONFIRMED = "unconfirmed"         # written, but not all could be read back
APPLIED = "applied"                 # matching driver values in the later read

# What became of one setting that could be used (status())
UNCHANGED = "unchanged"     # the wheelbase already had it: not written
QUEUED = "queued"           # waits for Apply
WRITE_FAILED = "write failed"   # failed, not run or unknown whether written
CONFIRMED = "confirmed"     # written and read back as written (what may
                            # count as confirmed: PresetApply.confirmed)
NOT_TAKEN = "not taken"     # written, but the wheelbase kept its value
UNREAD = "unread"           # written, but nothing could be read back
MISMATCH = "mismatch"       # written, but read back as another value
UNVERIFIED = "unverified"   # not written: taken to be there already, but
                            # that isn't known to be so now

# outcome: one of the results above; limited: some entries of the preset
# were left out or adjusted (see PresetApply.limited), whatever the outcome
Classification = namedtuple("Classification", "outcome limited")


def _ids(name, ids):
    """ids as a tuple of setting ids, each once. A text is no list of ids:
    "XYZ" would else be the three ids X, Y and Z."""
    if isinstance(ids, (str, bytes, bytearray)):
        raise ValueError(f"{name}: {ids!r} is no list of ids")
    ids = tuple(ids)
    for attr_id in ids:
        if not isinstance(attr_id, str):
            raise ValueError(f"{name}: {attr_id!r} is no setting id")
    if len(set(ids)) != len(ids):
        raise ValueError(f"{name}: an id is there twice")
    return ids


def _value(name, attr_id, value, none=False):
    if value is None and none:
        return
    # bool is an int too, but no value of a setting
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name}: {attr_id}={value!r} is no value")


def _values(name, values, none=False):
    """A copy of values that can't be changed: neither through the
    original dict nor through the copy."""
    copy = dict(values)
    _ids(name, copy)
    for attr_id, value in copy.items():
        _value(name, attr_id, value, none)
    return MappingProxyType(copy)


def _flag(name, value):
    """value if it is True or False: nothing else is taken for one, e.g.
    "False", which bool() takes for True."""
    if not isinstance(value, bool):
        raise ValueError(f"{name}: {value!r} is no bool")
    return value


def _inside(name, ids, allowed):
    outside = [a for a in ids if a not in allowed]
    if outside:
        raise ValueError(f"{name}: not among the requested settings: "
                         f"{', '.join(outside)}")


@dataclass(frozen=True, eq=False)
class PresetApply:
    """The facts about applying one preset. Every container is copied
    when it is made: changing what was passed in changes nothing here,
    and the copies can't be changed either (tuples, read-only mappings).
    Facts that contradict each other raise ValueError.

    requested: the settings of the preset this version knows, with valid
        values, {id: value}.
    ignored: ids (or keys) of entries left out when the preset was read:
        unknown settings or invalid values.
    skipped: requested settings not used: no control for them, the
        driver doesn't provide them on the connected wheelbase, or their
        value couldn't be read from it (unobserved). Without a wheelbase
        they say nothing about it (left over from the last one) and don't
        count.
    unobserved: those of skipped not used because their value couldn't
        be read reliably from the driver: whether they are provided isn't
        known, so the preset isn't known to be applied (classify()). Not
        written, never limited; with a wheelbase only.
    adjusted: requested settings shown as another value than asked for,
        e.g. a steering angle cut to what the wheelbase can do,
        {id: value used}. Without a wheelbase the limits come from no
        wheelbase connected now; then it is kept but doesn't count either.
    queued: what was handed on to be written, {id: value}; the adjusted
        value where there is one.
    unchanged: requested settings not handed on because the wheelbase was
        known to have that value already.
    written: queued settings whose write reported success.
    failed: queued settings whose write failed, was refused or not tried
        (device.write_tuning() names each of them).
    not_taken: those of written the wheelbase ignored: it keeps the value
        it had (answers.Answers). Limits the preset, as one skipped does.
    cache_readback: the immediate readings after writing; diagnostic only.
    readback: the later context-bound readings, {id: value or None};
        None or a missing id: nothing could be read.
    checking: waiting for the later read of a batch the driver accepted.
    device: a wheelbase was connected; True or False only.
    deferred: the queued settings wait for Apply, nothing was written;
        True or False only.
    assumed: requested settings not handed on because the value known
        for the wheelbase was the one asked for, but that value isn't
        known to be the wheelbase's now: neither unchanged nor written.
    batch_reliable: the write results of the whole batch written could be
        matched to what was handed on; True or False only. Since
        device.write_tuning() names the result of each setting, the app
        always leaves it True; False is kept for the type and its rules. The
        batch may hold settings pending before, of no preset: then False
        may come with nothing queued. It changes no fact and no status(),
        but with False nothing counts as confirmed (confirmed) and the
        result is never APPLIED.
    """
    requested: Mapping[str, int] = field(default_factory=dict)
    ignored: Tuple[str, ...] = ()
    skipped: Tuple[str, ...] = ()
    adjusted: Mapping[str, int] = field(default_factory=dict)
    queued: Mapping[str, int] = field(default_factory=dict)
    unchanged: Tuple[str, ...] = ()
    written: Tuple[str, ...] = ()
    failed: Tuple[str, ...] = ()
    readback: Mapping[str, Optional[int]] = field(default_factory=dict)
    device: bool = True
    deferred: bool = False
    assumed: Tuple[str, ...] = ()
    batch_reliable: bool = True
    unobserved: Tuple[str, ...] = ()
    cache_readback: Mapping[str, Optional[int]] = field(default_factory=dict)
    checking: bool = False
    not_taken: Tuple[str, ...] = ()

    def __post_init__(self):
        put = object.__setattr__        # frozen: only while it is made
        put(self, "requested", _values("requested", self.requested))
        put(self, "adjusted", _values("adjusted", self.adjusted))
        put(self, "queued", _values("queued", self.queued))
        put(self, "readback", _values("readback", self.readback, none=True))
        for name in ("ignored", "skipped", "unchanged", "written", "failed",
                     "assumed", "unobserved", "not_taken"):
            put(self, name, _ids(name, getattr(self, name)))
        put(self, "device", _flag("device", self.device))
        put(self, "deferred", _flag("deferred", self.deferred))
        put(self, "batch_reliable",
            _flag("batch_reliable", self.batch_reliable))
        self._check()

    def _check(self):
        requested = self.requested
        if set(self.ignored) & set(requested):
            raise ValueError("ignored: also among the requested settings")
        for name in ("skipped", "adjusted", "queued", "unchanged", "assumed"):
            _inside(name, getattr(self, name), requested)
        for attr_id, value in self.adjusted.items():
            if value == requested[attr_id]:
                raise ValueError(f"adjusted: {attr_id} is not adjusted")
        if set(self.skipped) & (set(self.adjusted) | set(self.queued)
                                | set(self.unchanged) | set(self.assumed)):
            raise ValueError("skipped: also adjusted, queued, unchanged or "
                             "assumed")
        if set(self.unobserved) - set(self.skipped):
            raise ValueError("unobserved: not among the skipped settings")
        if set(self.queued) & set(self.unchanged):
            raise ValueError("queued and unchanged at once")
        if set(self.assumed) & (set(self.queued) | set(self.unchanged)):
            raise ValueError("assumed: also queued or unchanged")
        for attr_id, value in self.queued.items():
            if value != self.adjusted.get(attr_id, requested[attr_id]):
                raise ValueError(f"queued: {attr_id}={value} is not the "
                                 "value asked for")
        results = set(self.written) | set(self.failed)
        if set(self.written) & set(self.failed):
            raise ValueError("written and failed at once")
        if set(self.not_taken) - set(self.written):
            raise ValueError("not_taken: not among the written settings")
        _flag("checking", self.checking)
        object.__setattr__(self, "cache_readback",
                           _values("cache_readback", self.cache_readback, none=True))
        _inside("cache_readback", self.cache_readback, results)
        if self.checking and (not self.written or self.failed or self.readback
                              or self.unobserved or not self.batch_reliable):
            raise ValueError("checking: expected accepted writes awaiting readback")
        if not self.device:
            if (self.queued or self.unchanged or results or self.readback
                    or self.deferred or self.assumed or self.unobserved
                    or not self.batch_reliable):
                raise ValueError("without a wheelbase nothing is written")
            return
        used = set(requested) - set(self.skipped)
        if set(self.queued) | set(self.unchanged) | set(self.assumed) != used:
            raise ValueError("every setting used is queued, unchanged or "
                             "assumed")
        if self.deferred:
            if not self.queued:
                raise ValueError("deferred: nothing waits for Apply")
            if results or self.readback or not self.batch_reliable:
                raise ValueError("deferred: nothing was written yet")
            return
        if results != set(self.queued):
            raise ValueError("every queued setting has a write result")
        _inside("readback", self.readback, results)

    # -- derived ---------------------------------------------------------
    @property
    def applicable(self):
        """The requested settings that are used, in their order. Without a
        wheelbase that can't be told: then all of them."""
        if not self.device:
            return tuple(self.requested)
        skipped = set(self.skipped)
        return tuple(a for a in self.requested if a not in skipped)

    @property
    def limited(self):
        """Whether entries of the preset were left out or adjusted:
        ignored when read, or, with a wheelbase, skipped or adjusted.
        Without one only ignored counts: skipped and adjusted then come
        from controls left as the last wheelbase had them, and say
        nothing about whether the preset suits any wheelbase. Skipped as
        unobserved doesn't count: those aren't known to be left out for
        good, they make the preset UNCONFIRMED instead (classify())."""
        if not self.device:
            return bool(self.ignored)
        unobserved = set(self.unobserved)
        return bool(self.ignored or self.adjusted or self.not_taken
                    or any(a not in unobserved for a in self.skipped))

    def status(self, attr_id):
        """What became of an applicable setting, with a wheelbase: one of
        UNCHANGED, UNVERIFIED, QUEUED, WRITE_FAILED, NOT_TAKEN, CONFIRMED,
        UNREAD, MISMATCH. A failed write stays WRITE_FAILED, also if the value
        read back matches. The facts of the setting alone, whether or not
        the batch was reliable: what counts as confirmed, confirmed tells."""
        if not self.device or attr_id not in self.applicable:
            raise ValueError(f"{attr_id} was not applied to a wheelbase")
        if attr_id in self.unchanged:
            return UNCHANGED
        if attr_id in self.assumed:
            return UNVERIFIED
        if self.deferred:
            return QUEUED
        if attr_id in self.failed:
            return WRITE_FAILED
        if attr_id in self.not_taken:
            return NOT_TAKEN
        value = self.readback.get(attr_id)
        if value is None:
            return UNREAD
        return CONFIRMED if value == self.queued[attr_id] else MISMATCH

    def with_status(self, status):
        """The applicable settings with that status, in their order."""
        return tuple(a for a in self.applicable if self.status(a) == status)

    @property
    def confirmed(self):
        """The applicable settings that count as confirmed, in their order:
        the UNCHANGED and CONFIRMED ones, of a reliable batch only. With
        batch_reliable False none, whatever their status(): what was read
        back or found there stays in status() and with_status(), but a
        write result that can't be matched for certain confirms nothing
        of the result. UNVERIFIED and NOT_TAKEN ones never; without a wheelbase none."""
        if not self.device or not self.batch_reliable:
            return ()
        return tuple(a for a in self.applicable
                     if self.status(a) in (UNCHANGED, CONFIRMED))


def classify(result):
    """The Classification of a PresetApply.

    The outcome, in this order:
    EMPTY: no settings at all; NOT_KNOWN: entries, but none this version
    can use. Neither depends on the wheelbase.
    NO_DEVICE: settings, but no wheelbase.
    UNCONFIRMED: none of the settings can be used on this wheelbase, and
    the value of at least one of them couldn't be read (unobserved).
    NONE_APPLICABLE: none of the settings can be used on this wheelbase,
    the driver provides none of them.
    PENDING: they wait for Apply.
    FAILED: the write of every applicable setting failed or is unconfirmed.
    PARTLY: not every write failed, but some failed or were read back as
    another value. It does not say that any setting is as asked for: all
    may differ when read back, or the writes that didn't fail may all be
    unread. Also if the wheelbase took none of them (all NOT_TAKEN). Which ones are, status() tells. Settings not written count as
    not failed: with every write failed and some UNCHANGED or UNVERIFIED
    ones, PARTLY, with none confirmed in the second case.
    UNCONFIRMED: none failed or differs, but some could not be read back
    (UNREAD), some were taken to be there already without that being
    known (UNVERIFIED), some were left out as unobserved (their value
    couldn't be read, so they weren't written), or the write results of
    the batch couldn't be matched for certain (not batch_reliable): then
    also if every setting was read back as written or found there
    already, and also if the batch held settings of no preset only.
    APPLIED: every applicable setting was read back as written, the
    wheelbase had it already or doesn't take it (not all of them), in a reliable batch, and none was left out
    as unobserved. Never with batch_reliable False.

    limited is told along with every outcome, so that a failure doesn't
    hide that the preset was also adjusted, and the other way round.
    batch_reliable isn't: it stays in the result whatever the outcome,
    also where the outcome comes before it (EMPTY to MISMATCH).
    """
    limited = result.limited
    if not result.requested:
        return Classification(NOT_KNOWN if result.ignored else EMPTY, limited)
    if not result.device:
        return Classification(NO_DEVICE, limited)
    applicable = result.applicable
    if not applicable:
        return Classification(UNCONFIRMED if result.unobserved
                              else NONE_APPLICABLE, limited)
    if result.deferred:
        return Classification(PENDING, limited)
    if result.checking:
        return Classification(CHECKING, limited)
    states = [result.status(a) for a in applicable]
    if WRITE_FAILED in states:
        everything = all(s == WRITE_FAILED for s in states)
        return Classification(FAILED if everything else PARTLY, limited)
    if MISMATCH in states or all(s == NOT_TAKEN for s in states):
        return Classification(PARTLY, limited)
    if (UNREAD in states or UNVERIFIED in states or result.unobserved
            or not result.batch_reliable):
        return Classification(UNCONFIRMED, limited)
    return Classification(APPLIED, limited)
