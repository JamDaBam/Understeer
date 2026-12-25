"""What became of applying a preset: the facts and how they are classified.
Pure: no GTK, no wheelbase, no files."""
import dataclasses

import pytest

from understeer import apply_result as r
from understeer.apply_result import Classification, PresetApply, classify

VALUES = {"FF": 70, "SHO": 40, "SEN": 900}


def flushed(requested=VALUES, failed=(), readback=None, **facts):
    """Every requested setting written; failed ones in failed, each read
    back as written unless readback says otherwise."""
    failed = tuple(failed)
    queued = {a: v for a, v in requested.items()
              if a not in facts.get("skipped", ())
              and a not in facts.get("unchanged", ())}
    back = dict(queued)
    back.update(readback or {})
    return PresetApply(requested=requested, queued=queued,
                       written=[a for a in queued if a not in failed],
                       failed=failed, readback=back, **facts)


def outcome(result):
    return classify(result).outcome


# --- outcomes ----------------------------------------------------------------

def test_all_written_and_read_back():
    result = flushed()
    assert classify(result) == Classification(r.APPLIED, False)
    assert result.with_status(r.CONFIRMED) == ("FF", "SHO", "SEN")


@pytest.mark.parametrize(("observed", "expected"), [
    (90, r.APPLIED), (70, r.PARTLY), (None, r.UNCONFIRMED),
])
def test_immediate_cache_match_is_not_preset_confirmation(observed, expected):
    result = PresetApply(requested={"brF": 90}, queued={"brF": 90},
                         written=("brF",), cache_readback={"brF": 90}, checking=True)
    assert outcome(result) == r.CHECKING
    assert result.confirmed == ()
    checked = dataclasses.replace(result, checking=False, readback={"brF": observed})
    assert outcome(checked) == expected


@pytest.mark.parametrize("written", [(), ("FF",)])
def test_matching_cache_does_not_confirm_a_failed_preset_write(written):
    queued = {"brF": 90, "FF": 50} if written else {"brF": 90}
    result = PresetApply(requested=queued, queued=queued, written=written,
                         failed=("brF",), cache_readback=queued)
    assert outcome(result) == (r.PARTLY if written else r.FAILED)
    assert result.status("brF") == r.WRITE_FAILED
    assert result.confirmed == ()


def test_all_already_there():
    """Nothing written, nothing failed: the wheelbase had every value."""
    result = PresetApply(requested=VALUES, unchanged=list(VALUES))
    assert classify(result) == Classification(r.APPLIED, False)
    assert result.written == () and result.failed == ()
    assert result.with_status(r.UNCHANGED) == ("FF", "SHO", "SEN")


def test_written_and_already_there():
    result = flushed(unchanged=["SHO"])
    assert classify(result) == Classification(r.APPLIED, False)
    assert result.status("SHO") == r.UNCHANGED
    assert result.status("FF") == r.CONFIRMED
    assert "SHO" not in result.written


def test_partly_not_supported():
    result = flushed(skipped=["SHO"])
    assert classify(result) == Classification(r.APPLIED, True)
    assert result.applicable == ("FF", "SEN")
    assert result.skipped == ("SHO",)


def test_nothing_supported():
    result = PresetApply(requested=VALUES, skipped=list(VALUES))
    assert classify(result) == Classification(r.NONE_APPLICABLE, True)


def test_empty_preset():
    assert classify(PresetApply()) == Classification(r.EMPTY, False)


def test_only_entries_this_version_cant_use():
    """Not the same as an empty preset."""
    result = PresetApply(ignored=["XYZ", "FF"])
    assert classify(result) == Classification(r.NOT_KNOWN, True)


@pytest.mark.parametrize("device", [True, False], ids=["device", "no-device"])
def test_empty_and_not_known_whatever_the_wheelbase(device):
    assert outcome(PresetApply(device=device)) == r.EMPTY
    assert outcome(PresetApply(ignored=["XYZ"], device=device)) == r.NOT_KNOWN


def test_valid_and_ignored_entries():
    result = flushed(ignored=["XYZ"])
    assert classify(result) == Classification(r.APPLIED, True)
    assert result.ignored == ("XYZ",)


def test_no_wheelbase_with_controls_left_from_the_last_one():
    """Controls left insensitive by the last wheelbase say nothing: no
    wheelbase is no "none applicable", and not limited either."""
    result = PresetApply(requested=VALUES, skipped=list(VALUES), device=False)
    assert classify(result) == Classification(r.NO_DEVICE, False)
    assert result.applicable == ("FF", "SHO", "SEN")


def test_no_wheelbase_still_tells_entries_left_out():
    result = PresetApply(requested=VALUES, ignored=["XYZ"], device=False)
    assert classify(result) == Classification(r.NO_DEVICE, True)


def test_pending():
    result = PresetApply(requested=VALUES, queued={"FF": 70, "SEN": 900},
                         unchanged=["SHO"], deferred=True)
    assert classify(result) == Classification(r.PENDING, False)
    assert result.with_status(r.QUEUED) == ("FF", "SEN")
    assert result.status("SHO") == r.UNCHANGED


def test_a_value_the_wheelbase_ignores_limits_the_preset():
    """Applied all the same, as with a setting not provided, however it is
    read back; it doesn't count as confirmed."""
    result = flushed(readback={"SHO": 100}, not_taken=("SHO",))
    assert classify(result) == Classification(r.APPLIED, True)
    assert result.status("SHO") == r.NOT_TAKEN
    assert result.confirmed == ("FF", "SEN")
    assert outcome(flushed(readback={"SHO": 100, "FF": 1},
                           not_taken=("SHO",))) == r.PARTLY
    assert outcome(flushed(failed=("FF",), not_taken=("SHO",))) == r.PARTLY


def test_nothing_taken_is_not_applied():
    assert classify(flushed({"SHO": 40}, readback={"SHO": 100},
                            not_taken=("SHO",))) == Classification(r.PARTLY, True)


def test_only_a_written_value_can_be_ignored():
    with pytest.raises(ValueError, match="not_taken"):
        flushed(failed=("SHO",), not_taken=("SHO",))


def test_pending_and_limited():
    result = PresetApply(requested=VALUES, skipped=["SHO"],
                         queued={"FF": 70, "SEN": 900}, deferred=True)
    assert classify(result) == Classification(r.PENDING, True)


# --- failed and unconfirmed writes ---------------------------------------------

def test_some_writes_failed():
    assert classify(flushed(failed=["SHO"])) == Classification(r.PARTLY, False)


def test_every_write_failed():
    result = flushed(failed=list(VALUES), readback={a: None for a in VALUES})
    assert classify(result) == Classification(r.FAILED, False)
    assert result.with_status(r.WRITE_FAILED) == ("FF", "SHO", "SEN")


def test_already_there_and_failed_writes_are_not_all_failed():
    """Three values already there and two unconfirmed writes: not
    everything failed, but not applied either."""
    requested = {"FF": 70, "SHO": 40, "SEN": 900, "FOR": 100, "SPR": 0}
    result = flushed(requested, unchanged=["FF", "SHO", "SEN"],
                     failed=["FOR", "SPR"])
    assert classify(result) == Classification(r.PARTLY, False)
    assert result.with_status(r.UNCHANGED) == ("FF", "SHO", "SEN")
    assert result.with_status(r.WRITE_FAILED) == ("FOR", "SPR")


def test_failed_while_limited_keeps_both():
    result = flushed(skipped=["SHO"], failed=["FF"])
    assert classify(result) == Classification(r.PARTLY, True)
    result = flushed(skipped=["SHO"], failed=["FF", "SEN"])
    assert classify(result) == Classification(r.FAILED, True)


def test_adjusted_value():
    """A steering angle cut to what the wheelbase can do: written as cut,
    but not as the preset asked."""
    requested = {"SEN": 1080, "FF": 70}
    result = PresetApply(requested=requested, adjusted={"SEN": 900},
                         queued={"SEN": 900, "FF": 70}, written=["SEN", "FF"],
                         readback={"SEN": 900, "FF": 70})
    assert classify(result) == Classification(r.APPLIED, True)
    assert result.requested["SEN"] == 1080 and result.adjusted["SEN"] == 900
    assert result.status("SEN") == r.CONFIRMED


# --- read back ----------------------------------------------------------------

def test_read_back_as_another_value():
    result = flushed(readback={"SHO": 30})
    assert classify(result) == Classification(r.PARTLY, False)
    assert result.status("SHO") == r.MISMATCH


@pytest.mark.parametrize("readback", [{"SHO": None}, "missing"],
                         ids=["none", "missing"])
def test_nothing_read_back(readback):
    """Not a failed write, but not confirmed either."""
    result = flushed()
    back = dict(result.readback)
    if readback == "missing":
        del back["SHO"]
    else:
        back.update(readback)
    result = dataclasses.replace(result, readback=back)
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert result.status("SHO") == r.UNREAD


@pytest.mark.parametrize("readback", [70, None], ids=["matches", "none"])
def test_failed_write_stays_failed_whatever_is_read_back(readback):
    result = flushed({"FF": 70}, failed=["FF"], readback={"FF": readback})
    assert classify(result) == Classification(r.FAILED, False)
    assert result.status("FF") == r.WRITE_FAILED


def test_failed_counts_before_mismatch_and_unread():
    result = flushed(failed=["FF"], readback={"SHO": 30, "SEN": None})
    assert outcome(result) == r.PARTLY
    assert [result.status(a) for a in VALUES] == [r.WRITE_FAILED, r.MISMATCH,
                                                   r.UNREAD]


def test_mismatch_counts_before_unread():
    assert outcome(flushed(readback={"SHO": 30, "SEN": None})) == r.PARTLY


# --- determinism and immutability -------------------------------------------------

def test_same_facts_same_result_in_the_order_of_the_preset():
    one = PresetApply(requested=VALUES, queued=VALUES,
                      written=["SEN", "FF", "SHO"], readback=VALUES)
    two = PresetApply(requested=VALUES, queued=VALUES,
                      written=["SHO", "SEN", "FF"], readback=VALUES)
    assert classify(one) == classify(two) == classify(one)
    assert one.with_status(r.CONFIRMED) == two.with_status(r.CONFIRMED) \
        == ("FF", "SHO", "SEN")


def test_result_cant_be_changed():
    result = flushed(skipped=["SHO"])
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.device = False
    with pytest.raises(TypeError):
        result.requested["FF"] = 1
    with pytest.raises(TypeError):
        result.readback["FF"] = None
    with pytest.raises(AttributeError):
        result.skipped.append("FF")


def test_changing_what_was_passed_in_changes_nothing():
    requested = dict(VALUES)
    queued = dict(VALUES)
    written = list(VALUES)
    readback = dict(VALUES)
    skipped = []
    result = PresetApply(requested=requested, queued=queued, written=written,
                         readback=readback, skipped=skipped)
    before = classify(result)
    requested["FOR"] = 100
    queued["FF"] = 1
    written.clear()
    readback["SHO"] = 30
    skipped.append("SEN")
    assert classify(result) == before == Classification(r.APPLIED, False)
    assert dict(result.requested) == VALUES and dict(result.queued) == VALUES
    assert result.written == ("FF", "SHO", "SEN")
    assert result.skipped == ()


# --- facts that contradict each other -----------------------------------------------

@pytest.mark.parametrize("facts", [
    dict(requested=VALUES, queued=VALUES, written=["FF", "SHO", "SEN"],
         failed=["FF"]),
    dict(requested=VALUES, queued=VALUES, deferred=True, written=["FF"]),
    dict(requested=VALUES, queued=VALUES, deferred=True, readback={"FF": 70}),
    dict(requested=VALUES, unchanged=list(VALUES), deferred=True),
    dict(requested=VALUES, queued=VALUES, written=["FF", "SHO"]),
    dict(requested=VALUES, queued={"FF": 70}),
    dict(requested=VALUES, queued=dict(VALUES, FOR=100)),
    dict(requested=VALUES, skipped=["FOR"]),
    dict(requested=VALUES, skipped=["FF"], queued=VALUES,
         written=list(VALUES)),
    dict(requested=VALUES, queued=VALUES, unchanged=["FF"],
         written=list(VALUES)),
    dict(requested=VALUES, queued=dict(VALUES, FF=71), written=list(VALUES)),
    dict(requested=VALUES, adjusted={"SEN": 900}, unchanged=list(VALUES)),
    dict(requested=VALUES, ignored=["FF"], unchanged=list(VALUES)),
    dict(requested=VALUES, unchanged=list(VALUES), readback={"FF": 70}),
    dict(requested=VALUES, device=False, queued=VALUES),
    dict(requested=VALUES, device=False, unchanged=["FF"]),
    dict(requested=VALUES, device=False, deferred=True),
    dict(requested=VALUES, unchanged=["FF", "FF", "SHO", "SEN"]),
    dict(requested={"FF": True}, unchanged=["FF"]),
    dict(requested={"FF": "70"}, unchanged=["FF"]),
    dict(requested={1: 70}),
    dict(requested=VALUES, queued=VALUES, written=list(VALUES),
         readback={"FF": "70"}),
], ids=[
    "written-and-failed",
    "deferred-but-written",
    "deferred-but-read-back",
    "deferred-without-queued",
    "queued-without-result",
    "used-but-neither-queued-nor-unchanged",
    "queued-but-not-requested",
    "skipped-but-not-requested",
    "skipped-and-queued",
    "queued-and-unchanged",
    "queued-not-the-value-asked-for",
    "adjusted-to-the-same-value",
    "ignored-and-requested",
    "read-back-without-write",
    "no-device-but-queued",
    "no-device-but-unchanged",
    "no-device-but-deferred",
    "id-twice",
    "bool-value",
    "text-value",
    "id-no-text",
    "read-back-no-value",
])
def test_contradicting_facts_are_refused(facts):
    with pytest.raises(ValueError):
        PresetApply(**facts)


def test_status_only_of_settings_applied_to_a_wheelbase():
    result = flushed(skipped=["SHO"])
    with pytest.raises(ValueError):
        result.status("SHO")
    with pytest.raises(ValueError):
        result.status("FOR")
    with pytest.raises(ValueError):
        PresetApply(requested=VALUES, device=False).status("FF")


def test_every_outcome_is_a_known_one():
    known = {r.EMPTY, r.NOT_KNOWN, r.NO_DEVICE, r.NONE_APPLICABLE, r.PENDING,
             r.FAILED, r.PARTLY, r.UNCONFIRMED, r.APPLIED}
    results = [PresetApply(), PresetApply(ignored=["X"]),
               PresetApply(requested=VALUES, device=False),
               PresetApply(requested=VALUES, skipped=list(VALUES)),
               PresetApply(requested=VALUES, queued=VALUES, deferred=True),
               flushed(failed=list(VALUES)), flushed(failed=["FF"]),
               flushed(readback={"FF": None}), flushed()]
    assert [outcome(x) for x in results] == [
        r.EMPTY, r.NOT_KNOWN, r.NO_DEVICE, r.NONE_APPLICABLE, r.PENDING,
        r.FAILED, r.PARTLY, r.UNCONFIRMED, r.APPLIED]
    assert {outcome(x) for x in results} == known


# --- R1: device and deferred are True or False, nothing else ------------------------

def _with_flag(name, value):
    """Facts that fit value as the flag name means it."""
    if name == "device":
        unchanged = list(VALUES) if value is True else []
        return dict(requested=VALUES, unchanged=unchanged, device=value)
    if value is True:
        return dict(requested=VALUES, queued=VALUES, deferred=True)
    return dict(requested=VALUES, unchanged=list(VALUES), deferred=value)


@pytest.mark.parametrize("name", ["device", "deferred"])
@pytest.mark.parametrize("value, expected", [
    (True, {"device": r.APPLIED, "deferred": r.PENDING}),
    (False, {"device": r.NO_DEVICE, "deferred": r.APPLIED}),
], ids=["True", "False"])
def test_flags_true_and_false(name, value, expected):
    result = PresetApply(**_with_flag(name, value))
    assert getattr(result, name) is value
    assert outcome(result) == expected[name]


@pytest.mark.parametrize("name", ["device", "deferred"])
@pytest.mark.parametrize("value", ["True", "False", "", 0, 1, None],
                         ids=["text-True", "text-False", "empty-text", "0", "1",
                              "None"])
def test_flags_take_nothing_but_a_bool(name, value):
    """"False" is no False, 1 no True: refused, not converted."""
    for meant in (True, False):
        facts = _with_flag(name, meant)
        facts[name] = value
        with pytest.raises(ValueError, match=f"{name}: .* is no bool"):
            PresetApply(**facts)


# --- R2: a list of ids is no text --------------------------------------------------

TWO = {"A": 1, "B": 2}

# Facts in which "AB", taken as the two ids A and B, would be valid: only
# the check of the container itself can refuse them.
ID_CONTAINERS = {
    "ignored": dict(ignored="AB"),
    "skipped": dict(requested=TWO, skipped="AB"),
    "unchanged": dict(requested=TWO, unchanged="AB"),
    "written": dict(requested=TWO, queued=TWO, written="AB", readback=TWO),
    "failed": dict(requested=TWO, queued=TWO, failed="AB"),
    "unobserved": dict(requested=TWO, skipped=["A", "B"], unobserved="AB"),
}


@pytest.mark.parametrize("name", list(ID_CONTAINERS))
def test_ids_as_a_list_or_tuple(name):
    facts = dict(ID_CONTAINERS[name])
    for kind in (list, tuple):
        facts[name] = kind("AB")
        assert getattr(PresetApply(**facts), name) == ("A", "B")


@pytest.mark.parametrize("name", list(ID_CONTAINERS))
@pytest.mark.parametrize("text", ["AB", b"AB", bytearray(b"AB")],
                         ids=["str", "bytes", "bytearray"])
def test_ids_not_as_a_text(name, text):
    facts = dict(ID_CONTAINERS[name], **{name: text})
    with pytest.raises(ValueError, match=f"{name}: .* is no list of ids"):
        PresetApply(**facts)


# --- R3: without a wheelbase only ignored entries are a known limit ---------------------

def test_offline_with_skipped_left_from_the_last_wheelbase():
    result = PresetApply(requested=VALUES, skipped=["SHO"], device=False)
    assert classify(result) == Classification(r.NO_DEVICE, False)
    assert result.skipped == ("SHO",)


def test_offline_with_adjusted():
    result = PresetApply(requested={"SEN": 1080, "FF": 70},
                         adjusted={"SEN": 900}, device=False)
    assert classify(result) == Classification(r.NO_DEVICE, False)
    assert dict(result.adjusted) == {"SEN": 900}


def test_offline_with_ignored_and_adjusted():
    result = PresetApply(requested={"SEN": 1080, "FF": 70},
                         adjusted={"SEN": 900}, ignored=["XYZ"], device=False)
    assert classify(result) == Classification(r.NO_DEVICE, True)


def test_offline_with_skipped_and_adjusted():
    result = PresetApply(requested={"SEN": 1080, "FF": 70, "SHO": 40},
                         skipped=["SHO"], adjusted={"SEN": 900}, device=False)
    assert classify(result) == Classification(r.NO_DEVICE, False)
    assert result.skipped == ("SHO",) and dict(result.adjusted) == {"SEN": 900}


def test_with_a_wheelbase_adjusted_is_a_limit():
    result = PresetApply(requested={"SEN": 1080, "FF": 70},
                         adjusted={"SEN": 900}, unchanged=["SEN", "FF"])
    assert classify(result) == Classification(r.APPLIED, True)


# --- R4: PARTLY doesn't mean that anything is as asked for ------------------------

def _nothing_as_asked(result):
    states = [result.status(a) for a in result.applicable]
    return r.CONFIRMED not in states and r.UNCHANGED not in states


def test_partly_with_every_value_read_back_otherwise():
    result = flushed(readback={"FF": 60, "SHO": 30, "SEN": 540})
    assert classify(result) == Classification(r.PARTLY, False)
    assert result.with_status(r.MISMATCH) == ("FF", "SHO", "SEN")
    assert _nothing_as_asked(result)


def test_partly_with_failed_writes_and_the_rest_unread():
    result = flushed(failed=["FF"], readback={"FF": None, "SHO": None,
                                              "SEN": None})
    assert classify(result) == Classification(r.PARTLY, False)
    assert result.with_status(r.UNREAD) == ("SHO", "SEN")
    assert _nothing_as_asked(result)


def test_partly_with_failed_mismatch_and_unread():
    result = flushed(failed=["FF"], readback={"SHO": 30, "SEN": None})
    assert classify(result) == Classification(r.PARTLY, False)
    assert [result.status(a) for a in VALUES] == [r.WRITE_FAILED, r.MISMATCH,
                                                   r.UNREAD]
    assert _nothing_as_asked(result)


# --- M1: values taken to be there already, not known to be so ------------------------

def assuming(assumed, requested=VALUES, failed=(), readback=None, **facts):
    """As flushed(), with the settings in assumed left out: not written,
    taken to be on the wheelbase already."""
    assumed = tuple(assumed)
    left = {a: v for a, v in requested.items() if a not in assumed}
    queued = {a: v for a, v in left.items()
              if a not in facts.get("skipped", ())
              and a not in facts.get("unchanged", ())}
    back = dict(queued)
    back.update(readback or {})
    return PresetApply(requested=requested, queued=queued,
                       written=[a for a in queued if a not in failed],
                       failed=tuple(failed), readback=back, assumed=assumed,
                       **facts)


def test_only_assumed():
    result = PresetApply(requested=VALUES, assumed=list(VALUES))
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert result.with_status(r.UNVERIFIED) == ("FF", "SHO", "SEN")
    assert result.confirmed == ()
    assert result.written == result.failed == () and not result.readback


def test_assumed_and_unchanged():
    result = PresetApply(requested=VALUES, unchanged=["FF"],
                         assumed=["SHO", "SEN"])
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert [result.status(a) for a in VALUES] == [r.UNCHANGED, r.UNVERIFIED,
                                                   r.UNVERIFIED]
    assert result.confirmed == ("FF",)


def test_assumed_and_written():
    """Confirmed, unchanged and unverified ones: not applied as a whole."""
    requested = dict(VALUES, FOR=100)
    result = assuming(["SHO"], requested, unchanged=["FOR"])
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert [result.status(a) for a in requested] == [
        r.CONFIRMED, r.UNVERIFIED, r.CONFIRMED, r.UNCHANGED]
    assert result.confirmed == ("FF", "SEN", "FOR")


def test_assumed_and_unread():
    result = assuming(["SHO"], readback={"SEN": None})
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert [result.status(a) for a in VALUES] == [r.CONFIRMED, r.UNVERIFIED,
                                                   r.UNREAD]
    assert result.confirmed == ("FF",)


def test_assumed_and_mismatch():
    result = assuming(["SHO"], readback={"SEN": 540})
    assert classify(result) == Classification(r.PARTLY, False)
    assert result.status("SEN") == r.MISMATCH
    assert result.status("SHO") == r.UNVERIFIED


def test_assumed_and_failed():
    result = assuming(["SHO"], failed=["FF"])
    assert classify(result) == Classification(r.PARTLY, False)
    assert result.confirmed == ("SEN",)


def test_assumed_and_every_write_failed():
    """Every write failed, the rest unverified: not FAILED, as not every
    setting failed, but nothing is confirmed."""
    result = assuming(["SHO"], failed=["FF", "SEN"])
    assert classify(result) == Classification(r.PARTLY, False)
    assert result.with_status(r.WRITE_FAILED) == ("FF", "SEN")
    assert result.confirmed == ()


def test_assumed_while_pending():
    result = PresetApply(requested=VALUES, queued={"FF": 70, "SEN": 900},
                         assumed=["SHO"], deferred=True)
    assert classify(result) == Classification(r.PENDING, False)
    assert [result.status(a) for a in VALUES] == [r.QUEUED, r.UNVERIFIED,
                                                   r.QUEUED]
    assert result.confirmed == ()


def test_assumed_and_limited():
    result = assuming(["FF"], skipped=["SHO"], ignored=["XYZ"])
    assert classify(result) == Classification(r.UNCONFIRMED, True)
    assert result.applicable == ("FF", "SEN")
    assert result.skipped == ("SHO",) and result.ignored == ("XYZ",)


def test_assumed_and_adjusted():
    """A steering angle cut to what the wheelbase can do, which is taken
    to be there already."""
    result = PresetApply(requested={"SEN": 1080, "FF": 70},
                         adjusted={"SEN": 900}, assumed=["SEN"],
                         queued={"FF": 70}, written=["FF"], readback={"FF": 70})
    assert classify(result) == Classification(r.UNCONFIRMED, True)
    assert result.status("SEN") == r.UNVERIFIED
    assert result.requested["SEN"] == 1080 and result.adjusted["SEN"] == 900


def test_assumed_cant_be_changed():
    assumed = ["SHO", "SEN"]
    result = PresetApply(requested=VALUES, unchanged=["FF"], assumed=assumed)
    assumed.append("FF")
    assumed.remove("SHO")
    assert result.assumed == ("SHO", "SEN")
    with pytest.raises(AttributeError):
        result.assumed.append("FF")
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.assumed = ()


@pytest.mark.parametrize("facts", [
    dict(requested=VALUES, queued=VALUES, written=list(VALUES), assumed=["FF"]),
    dict(requested=VALUES, unchanged=list(VALUES), assumed=["FF"]),
    dict(requested=VALUES, skipped=["FF"], unchanged=["SHO", "SEN"],
         assumed=["FF"]),
    dict(requested=VALUES, unchanged=list(VALUES), assumed=["FOR"]),
    dict(requested=VALUES, assumed=list(VALUES), device=False),
    dict(requested=VALUES, assumed=["FF", "FF", "SHO", "SEN"]),
    dict(requested=VALUES, assumed=["FF"], unchanged=["SHO"]),
    dict(requested=VALUES, assumed=["FF"], queued={"SHO": 40, "SEN": 900},
         written=["SHO", "SEN"], readback={"FF": 70, "SHO": 40}),
    dict(requested=VALUES, assumed=["FF"], queued={"SHO": 40, "SEN": 900},
         written=["FF", "SHO", "SEN"]),
    dict(requested=VALUES, assumed=["FF"], queued={"SHO": 40, "SEN": 900},
         written=["SHO", "SEN"], failed=["FF"]),
    dict(requested=VALUES, assumed=[1, "SHO", "SEN"]),
    dict(requested=VALUES, assumed=list(VALUES), deferred=True),
], ids=[
    "assumed-and-queued",
    "assumed-and-unchanged",
    "assumed-and-skipped",
    "assumed-not-requested",
    "assumed-without-device",
    "assumed-twice",
    "used-but-not-all-placed",
    "assumed-read-back",
    "assumed-written",
    "assumed-failed",
    "assumed-id-no-text",
    "deferred-with-only-assumed",
])
def test_contradicting_assumed_facts_are_refused(facts):
    with pytest.raises(ValueError):
        PresetApply(**facts)


@pytest.mark.parametrize("kind", [list, tuple], ids=["list", "tuple"])
def test_assumed_as_a_list_or_tuple(kind):
    result = PresetApply(requested=TWO, assumed=kind("AB"))
    assert result.assumed == ("A", "B")


@pytest.mark.parametrize("text", ["AB", b"AB", bytearray(b"AB")],
                         ids=["str", "bytes", "bytearray"])
def test_assumed_not_as_a_text(text):
    """"AB" taken as the ids A and B would be valid: only the check of
    the container refuses it."""
    with pytest.raises(ValueError, match="assumed: .* is no list of ids"):
        PresetApply(requested=TWO, assumed=text)


# --- M1: write results of a batch that can't be matched for certain --------------------

def unreliable(result):
    return dataclasses.replace(result, batch_reliable=False)


def test_batch_reliable_by_default():
    result = flushed()
    assert result.batch_reliable is True
    assert result.confirmed == ("FF", "SHO", "SEN")


@pytest.mark.parametrize("value", ["True", "False", "", 0, 1, None],
                         ids=["text-True", "text-False", "empty-text", "0", "1",
                              "None"])
def test_batch_reliable_takes_nothing_but_a_bool(value):
    for facts in (dict(requested=VALUES, queued=VALUES, written=list(VALUES),
                       readback=VALUES),
                  dict(requested=VALUES, unchanged=list(VALUES))):
        with pytest.raises(ValueError, match="batch_reliable: .* is no bool"):
            PresetApply(batch_reliable=value, **facts)


def test_unreliable_batch_with_everything_as_written():
    """Every write reported success and was read back as written, but the
    results of the batch can't be matched for certain: not applied."""
    reliable = flushed()
    result = unreliable(reliable)
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert result.with_status(r.CONFIRMED) == ("FF", "SHO", "SEN")
    assert result.confirmed == ()
    assert (result.written, result.failed, dict(result.readback)) == (
        reliable.written, reliable.failed, dict(reliable.readback))


def test_unreliable_batch_and_failed_writes():
    result = unreliable(flushed(failed=["FF"]))
    assert classify(result) == Classification(r.PARTLY, False)
    assert result.failed == ("FF",) and result.batch_reliable is False
    assert result.confirmed == ()
    result = unreliable(flushed(failed=list(VALUES)))
    assert classify(result) == Classification(r.FAILED, False)
    assert result.batch_reliable is False


def test_unreliable_batch_and_mismatch():
    result = unreliable(flushed(readback={"SHO": 30}))
    assert classify(result) == Classification(r.PARTLY, False)
    assert result.status("SHO") == r.MISMATCH and result.confirmed == ()


def test_unreliable_batch_and_unread():
    result = unreliable(flushed(readback={"SHO": None}))
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert result.status("SHO") == r.UNREAD


def test_unreliable_batch_and_assumed():
    result = unreliable(assuming(["SHO"]))
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert result.confirmed == ()


def test_unreliable_batch_while_limited():
    result = unreliable(flushed(skipped=["SHO"], ignored=["XYZ"]))
    assert classify(result) == Classification(r.UNCONFIRMED, True)
    assert result.limited is True and result.batch_reliable is False


def test_unreliable_batch_of_other_settings_only():
    """Nothing of the preset was written (the wheelbase had it, or it is
    unverified), but settings pending before were, in an unreliable
    batch: never APPLIED, nothing confirmed, but what the preset found
    stays, and so does the batch's problem."""
    result = PresetApply(requested=VALUES, unchanged=list(VALUES),
                         batch_reliable=False)
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert result.confirmed == ()
    assert result.with_status(r.UNCHANGED) == ("FF", "SHO", "SEN")
    assert result.unchanged == ("FF", "SHO", "SEN")
    assert result.batch_reliable is False
    result = PresetApply(requested=VALUES, assumed=list(VALUES),
                         batch_reliable=False)
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert result.confirmed == () and result.batch_reliable is False


@pytest.mark.parametrize("facts, expected", [
    (dict(), Classification(r.EMPTY, False)),
    (dict(ignored=["XYZ"]), Classification(r.NOT_KNOWN, True)),
    (dict(requested=VALUES, skipped=list(VALUES)),
     Classification(r.NONE_APPLICABLE, True)),
], ids=["empty", "not-known", "none-applicable"])
def test_unreliable_batch_of_a_preset_not_applied(facts, expected):
    """A batch of other settings, pending before: the preset still isn't
    applied, and the batch's problem stays."""
    result = PresetApply(batch_reliable=False, **facts)
    assert classify(result) == expected
    assert result.batch_reliable is False and result.confirmed == ()


@pytest.mark.parametrize("facts", [
    dict(requested=VALUES, device=False, batch_reliable=False),
    dict(requested=VALUES, queued=VALUES, deferred=True, batch_reliable=False),
], ids=["no-device", "deferred"])
def test_unreliable_batch_where_nothing_was_written(facts):
    with pytest.raises(ValueError):
        PresetApply(**facts)


def test_new_facts_left_out_give_the_results_of_before():
    """assumed=() and batch_reliable=True are the facts of before: the
    results of every outcome stay as they were."""
    results = [PresetApply(), PresetApply(ignored=["X"]),
               PresetApply(requested=VALUES, device=False),
               PresetApply(requested=VALUES, skipped=list(VALUES)),
               PresetApply(requested=VALUES, queued=VALUES, deferred=True),
               flushed(failed=list(VALUES)), flushed(failed=["FF"]),
               flushed(readback={"FF": None}), flushed(readback={"FF": 60}),
               flushed(skipped=["SHO"]), flushed()]
    for result in results:
        explicit = dataclasses.replace(result, assumed=(), batch_reliable=True)
        assert classify(explicit) == classify(result)
        assert result.assumed == () and result.batch_reliable is True


# --- M1a: an unreliable batch is never APPLIED and confirms nothing -------------------

def same_facts(one, two):
    """Every fact but batch_reliable the same, and every status too."""
    names = ("requested", "ignored", "skipped", "adjusted", "queued",
             "unchanged", "written", "failed", "readback", "device",
             "deferred", "assumed")
    facts = [getattr(one, n) == getattr(two, n) for n in names]
    states = [one.status(a) == two.status(a) for a in one.applicable] \
        if one.device else []
    return all(facts) and all(states)


def test_unreliable_batch_with_unchanged_and_confirmed():
    reliable = flushed(unchanged=["SHO"])
    result = unreliable(reliable)
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert result.confirmed == ()
    assert [result.status(a) for a in VALUES] == [r.CONFIRMED, r.UNCHANGED,
                                                   r.CONFIRMED]
    assert same_facts(result, reliable)


def test_unreliable_batch_with_unchanged_and_unverified():
    reliable = PresetApply(requested=VALUES, unchanged=["FF"],
                           assumed=["SHO", "SEN"])
    result = unreliable(reliable)
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert result.confirmed == ()
    assert [result.status(a) for a in VALUES] == [r.UNCHANGED, r.UNVERIFIED,
                                                   r.UNVERIFIED]
    assert same_facts(result, reliable)


def test_unreliable_batch_with_unchanged_and_failed():
    reliable = flushed(unchanged=["SHO"], failed=["FF"])
    result = unreliable(reliable)
    assert classify(result) == Classification(r.PARTLY, False)
    assert result.confirmed == ()
    assert [result.status(a) for a in VALUES] == [r.WRITE_FAILED, r.UNCHANGED,
                                                   r.CONFIRMED]
    assert same_facts(result, reliable)


def test_unreliable_batch_with_unchanged_and_mismatch():
    reliable = flushed(unchanged=["SHO"], readback={"SEN": 540})
    result = unreliable(reliable)
    assert classify(result) == Classification(r.PARTLY, False)
    assert result.confirmed == ()
    assert [result.status(a) for a in VALUES] == [r.CONFIRMED, r.UNCHANGED,
                                                   r.MISMATCH]
    assert same_facts(result, reliable)


def test_unreliable_batch_with_only_unchanged_while_limited():
    reliable = PresetApply(requested=VALUES, skipped=["SHO"], ignored=["XYZ"],
                           unchanged=["FF", "SEN"])
    result = unreliable(reliable)
    assert classify(result) == Classification(r.UNCONFIRMED, True)
    assert result.confirmed == ()
    assert result.with_status(r.UNCHANGED) == ("FF", "SEN")
    assert same_facts(result, reliable)


@pytest.mark.parametrize("make", [
    lambda: flushed(),
    lambda: PresetApply(requested=VALUES, unchanged=list(VALUES)),
    lambda: flushed(unchanged=["FF"]),
    lambda: PresetApply(requested={"SEN": 1080, "FF": 70},
                        adjusted={"SEN": 900}, queued={"SEN": 900, "FF": 70},
                        written=["SEN", "FF"], readback={"SEN": 900, "FF": 70}),
    lambda: flushed(skipped=["SHO"]),
    lambda: flushed(ignored=["XYZ"]),
    lambda: assuming(["SHO"]),
    lambda: PresetApply(requested=VALUES, assumed=list(VALUES)),
    lambda: flushed(readback={"SHO": None}),
    lambda: flushed(readback={"SHO": 30}),
    lambda: flushed(failed=["FF"]),
    lambda: flushed(failed=list(VALUES)),
    lambda: PresetApply(),
    lambda: PresetApply(ignored=["XYZ"]),
    lambda: PresetApply(requested=VALUES, skipped=list(VALUES)),
], ids=[
    "all-written",
    "all-unchanged",
    "written-and-unchanged",
    "adjusted-and-written",
    "skipped-and-written",
    "ignored-and-written",
    "assumed-and-written",
    "only-assumed",
    "unread",
    "mismatch",
    "one-failed",
    "all-failed",
    "empty",
    "not-known",
    "none-applicable",
])
def test_unreliable_batch_is_never_applied(make):
    reliable = make()
    result = unreliable(reliable)
    assert outcome(result) != r.APPLIED
    assert result.confirmed == ()
    assert classify(result).limited == classify(reliable).limited
    assert same_facts(result, reliable)


# --- E1 (D2a): settings left out as their value couldn't be read -------------------

def test_unobserved_alone():
    """None of it used, as none of its values could be read: not known to
    be applied, and no limit (not known to be left out for good)."""
    result = PresetApply(requested=VALUES, skipped=list(VALUES),
                         unobserved=list(VALUES))
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert result.unobserved == ("FF", "SHO", "SEN")
    assert result.applicable == () and result.written == ()


def test_unobserved_and_not_provided_none_applicable():
    """Some not provided (1), some not read (2), none used: UNCONFIRMED,
    limited by the one not provided."""
    result = PresetApply(requested=VALUES, skipped=list(VALUES),
                         unobserved=["FF"])
    assert classify(result) == Classification(r.UNCONFIRMED, True)


def test_not_provided_only_stays_none_applicable():
    result = PresetApply(requested=VALUES, skipped=list(VALUES))
    assert classify(result) == Classification(r.NONE_APPLICABLE, True)


def test_unobserved_and_the_rest_confirmed():
    """Everything written read back as written, one left out as not read:
    never APPLIED, not limited, the rest still confirmed."""
    result = flushed(skipped=["SHO"], unobserved=["SHO"])
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert result.confirmed == ("FF", "SEN")
    assert result.applicable == ("FF", "SEN")


def test_unobserved_and_not_provided_and_the_rest_confirmed():
    result = flushed(skipped=["SHO", "SEN"], unobserved=["SHO"])
    assert classify(result) == Classification(r.UNCONFIRMED, True)


def test_unobserved_and_all_unchanged():
    result = PresetApply(requested=VALUES, skipped=["FF"], unobserved=["FF"],
                         unchanged=["SHO", "SEN"])
    assert classify(result) == Classification(r.UNCONFIRMED, False)


@pytest.mark.parametrize("make, expected", [
    (lambda: flushed(failed=["FF", "SEN"], skipped=["SHO"], unobserved=["SHO"]),
     r.FAILED),
    (lambda: flushed(failed=["FF"], skipped=["SHO"], unobserved=["SHO"]),
     r.PARTLY),
    (lambda: flushed(readback={"FF": 60}, skipped=["SHO"], unobserved=["SHO"]),
     r.PARTLY),
    (lambda: PresetApply(requested=VALUES, queued={"FF": 70, "SEN": 900},
                         deferred=True, skipped=["SHO"], unobserved=["SHO"]),
     r.PENDING),
], ids=["failed", "partly-failed", "partly-mismatch", "pending"])
def test_unobserved_keeps_the_outcomes_before_it(make, expected):
    """FAILED and PARTLY count before it; PENDING stays PENDING."""
    result = make()
    assert classify(result) == Classification(expected, False)


def test_unobserved_with_an_unreliable_batch():
    result = dataclasses.replace(flushed(skipped=["SHO"], unobserved=["SHO"]),
                                 batch_reliable=False)
    assert classify(result) == Classification(r.UNCONFIRMED, False)
    assert result.confirmed == ()


def test_limited_without_unobserved_as_before():
    """Without unobserved every skipped setting is a limit, as before."""
    for result in (flushed(skipped=["SHO"]),
                   PresetApply(requested=VALUES, skipped=list(VALUES))):
        explicit = dataclasses.replace(result, unobserved=())
        assert classify(explicit) == classify(result)
        assert classify(result).limited is True


def test_new_unobserved_left_out_gives_the_results_of_before():
    """unobserved=() is the fact of before: every outcome stays."""
    results = [PresetApply(), PresetApply(ignored=["X"]),
               PresetApply(requested=VALUES, device=False),
               PresetApply(requested=VALUES, skipped=list(VALUES)),
               PresetApply(requested=VALUES, queued=VALUES, deferred=True),
               flushed(failed=list(VALUES)), flushed(failed=["FF"]),
               flushed(readback={"FF": None}), flushed(readback={"FF": 60}),
               flushed(skipped=["SHO"]), flushed()]
    for result in results:
        assert result.unobserved == ()
        assert classify(dataclasses.replace(result, unobserved=())) == classify(result)


@pytest.mark.parametrize("facts", [
    dict(requested=VALUES, unobserved=["FF"]),
    dict(requested=VALUES, skipped=["SHO"], unobserved=["FF"]),
    dict(requested=VALUES, unobserved=["FOR"]),
    dict(requested=VALUES, skipped=["FF"], unobserved=["FF"], device=False),
    dict(requested=VALUES, skipped=["FF", "SHO"], unobserved=["FF", "FF"]),
    dict(requested=VALUES, skipped=["FF"], unobserved=["FF"],
         unchanged=["FF", "SHO", "SEN"]),
], ids=[
    "unobserved-not-skipped",
    "unobserved-another-than-skipped",
    "unobserved-not-requested",
    "unobserved-without-a-wheelbase",
    "unobserved-twice",
    "unobserved-and-unchanged",
])
def test_contradicting_unobserved_facts_are_refused(facts):
    with pytest.raises(ValueError):
        PresetApply(**facts)


def test_unobserved_cant_be_changed():
    ids = ["SHO"]
    result = flushed(skipped=["SHO"], unobserved=ids)
    ids.append("FF")
    assert result.unobserved == ("SHO",)
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.unobserved = ()


def test_status_of_an_unobserved_setting_is_refused():
    """Not applicable: no status, as for any setting left out."""
    result = flushed(skipped=["SHO"], unobserved=["SHO"])
    with pytest.raises(ValueError):
        result.status("SHO")
