import pathlib

import pytest

from understeer import i18n, settings
from understeer.settings import (ADVANCED_GROUPS, SETTINGS, SETTINGS_BY_ID, SIM_DEFAULTS,
                                 TABS, changes, compare, format_value)


def test_ids_are_unique():
    assert len(SETTINGS_BY_ID) == len(SETTINGS)


@pytest.mark.parametrize("s", SETTINGS, ids=lambda s: s["id"])
def test_setting_is_complete(s):
    assert s["page"] in {key for key, _title in TABS}
    assert s["group"] and s["label"] and s["desc"]
    assert s["icon"].endswith("-symbolic")
    if s.get("kind") == "choice":
        values = [v for v, _l in s["choices"]]
        assert len(values) == len(set(values))
    else:
        assert s["lo"] < s["hi"]
        assert all(s["lo"] <= v <= s["hi"] for v in s.get("quick", []))


@pytest.mark.parametrize("attr_id, value", SIM_DEFAULTS.items())
def test_sim_default_is_valid(attr_id, value):
    s = SETTINGS_BY_ID[attr_id]
    if s.get("kind") == "choice":
        assert value in [v for v, _l in s["choices"]]
    else:
        assert s["lo"] <= value <= s["hi"]


@pytest.fixture
def english(monkeypatch):
    """Source texts, whatever language the system uses."""
    monkeypatch.setattr(i18n, "_CATALOG", {})


@pytest.mark.parametrize("attr_id, value, text", [
    ("SEN", 900, "900°"),
    ("SEN", 0, "Auto"),
    ("FF", 70, "70 %"),
    ("INT", 3, "3"),
    ("DRI", 0, "Off"),
    ("DRI", -3, "Counter-steer 3"),
    ("DRI", 2, "Centering +2"),
    ("BLI", 0, "Off"),
    ("BLI", 60, "60 %"),
    ("BLI", 101, "Always on"),
    ("FFS", 1, "Peak"),
    ("FFS", 9, "9"),            # value the app does not know
])
def test_format_value(english, attr_id, value, text):
    assert format_value(SETTINGS_BY_ID[attr_id], value) == text


def test_format_value_translated(monkeypatch):
    monkeypatch.setattr(i18n, "_CATALOG", {"Peak": "Spitze"})
    assert format_value(SETTINGS_BY_ID["FFS"], 1) == "Spitze"


# The paddle modes as hid-fanatecff numbers them and Fanatec names them
# (CSL DD manual, 5.6.14): mode 1 is the clutch bite point, where both
# paddles work in parallel, not independently.
ACP_CHOICES = [(1, "Clutch Bite Point (CbP)"),
               (2, "Clutch / Handbrake (CH)"),
               (3, "Brake / Throttle (Bt)"),
               (4, "Analogue Axes (AnA)")]


def test_acp_choices():
    """The values written stay 1 to 4, each with its mode."""
    assert SETTINGS_BY_ID["ACP"]["choices"] == ACP_CHOICES


@pytest.mark.parametrize("value, text", ACP_CHOICES)
def test_format_value_acp(english, value, text):
    assert format_value(SETTINGS_BY_ID["ACP"], value) == text


def test_acp_mode_1_translations():
    locale = pathlib.Path(__file__).resolve().parent.parent / "locale"
    de = i18n.parse_po((locale / "de.po").read_text(encoding="utf-8"))
    en = i18n.parse_po((locale / "en.po").read_text(encoding="utf-8"))
    assert de["Clutch Bite Point (CbP)"] == "Kupplungsschleifpunkt (CbP)"
    assert en["Clutch Bite Point (CbP)"] == "Clutch Bite Point (CbP)"
    assert "Independent (CbP)" not in de and "Independent (CbP)" not in en


def test_format_value_acp_german(monkeypatch):
    locale = pathlib.Path(__file__).resolve().parent.parent / "locale"
    monkeypatch.setattr(i18n, "_CATALOG", i18n.parse_po(
        (locale / "de.po").read_text(encoding="utf-8")))
    assert format_value(SETTINGS_BY_ID["ACP"], 1) == "Kupplungsschleifpunkt (CbP)"


def test_advanced_groups_exist():
    assert ADVANCED_GROUPS <= {s["group"] for s in SETTINGS}


def test_changes_in_settings_order():
    before = {"SEN": 900, "FF": 70, "DPR": 10}
    after = {"DPR": 0, "FF": 85, "SEN": 900, "SHO": 40}
    # unchanged SEN left out; SHO missing before; ordered as in SETTINGS
    assert changes(before, after) == [("FF", 70, 85), ("DPR", 10, 0),
                                      ("SHO", None, 40)]
    assert changes(after, after) == []


@pytest.mark.parametrize("attr, value, kept", [
    ("SEN", 2356, 2350),            # hid-fanatecff rounds down to tens
    ("SEN", 0, 0),                  # Auto
    ("SHO", 35, 30),
    ("FF", 73, 73),                 # in steps of one
    ("DRI", -3, -3),
])
def test_fit_step(attr, value, kept):
    assert settings.fit_step(settings.SETTINGS_BY_ID[attr], value) == kept


# Where SettingTile.set() put a slider before slider_position() existed:
#   auto = bool(setting.get("auto")) and value == 0
#   position = upper if auto else fit_step(setting, value)
# GTK keeps the position within the slider's range afterwards; that is
# not part of slider_position(), so a position may lie outside it.
@pytest.mark.parametrize("attr, value, upper, expected", [
    ("SEN", 900, 2520, (False, 900)),           # valid, unchanged
    ("SEN", 90, 2520, (False, 90)),             # lowest
    ("SEN", 2520, 2520, (False, 2520)),         # highest
    ("SEN", 2356, 2520, (False, 2350)),         # in steps of ten
    ("SEN", 1080, 900, (False, 1080)),          # above the wheelbase: GTK cuts
    ("SEN", 540, 900, (False, 540)),            # below it
    ("SEN", 0, 2520, (True, 2520)),             # Auto: the end of the slider
    ("SEN", 0, 900, (True, 900)),               # ... of this wheelbase
    ("SHO", 35, 100, (False, 30)),
    ("SHO", 0, 100, (False, 0)),                # 0 is Auto only with "auto"
    ("FF", 73, 100, (False, 73)),
    ("DRI", -3, 3, (False, -3)),
    ("DRI", -5, 3, (False, -5)),
], ids=lambda v: str(v))
def test_slider_position(attr, value, upper, expected):
    assert settings.slider_position(SETTINGS_BY_ID[attr], value, upper) == expected


@pytest.mark.parametrize("s", [s for s in SETTINGS if s.get("kind") != "choice"],
                         ids=lambda s: s["id"])
def test_slider_position_as_before(s):
    """For every slider and value in its range: what set() did before."""
    for value in range(s["lo"], s["hi"] + 1):
        auto = bool(s.get("auto")) and value == 0
        before = s["hi"] if auto else settings.fit_step(s, value)
        assert settings.slider_position(s, value, s["hi"]) == (auto, before)


# --- D2a: settings.plausible(), what the driver takes for a value ---------------

# hid-fanatecff 0.3.0 (hid-ftec.h): the limits of every value but the
# steering angle, whose highest one depends on the wheelbase
LIMITS = {
    "FF": (0, 100), "SHO": (0, 100), "BLI": (0, 101), "FFS": (0, 1),
    "DRI": (-5, 3), "FOR": (0, 120), "SPR": (0, 120), "DPR": (0, 120),
    "NDP": (0, 100), "NFR": (0, 100), "brF": (0, 100), "FEI": (0, 100),
    "ACP": (1, 4), "INT": (0, 20), "NIN": (0, 100), "FUL": (0, 100),
}


def test_driver_limits_cover_every_setting():
    """Every setting of the app has limits; nothing else has."""
    assert set(settings.DRIVER_LIMITS) == {s["id"] for s in SETTINGS}
    assert {a: v for a, v in settings.DRIVER_LIMITS.items() if a != "SEN"} == LIMITS
    assert settings.DRIVER_LIMITS["SEN"] == (90, None)


@pytest.mark.parametrize("attr_id", sorted(LIMITS))
def test_plausible_limits(attr_id):
    """Each limit is taken, one beyond it isn't: nothing cut."""
    lo, hi = LIMITS[attr_id]
    for angles in ((2520, 2530), (900, None), (1080, 1090)):
        assert settings.plausible(attr_id, lo, *angles)
        assert settings.plausible(attr_id, hi, *angles)
        assert not settings.plausible(attr_id, lo - 1, *angles)
        assert not settings.plausible(attr_id, hi + 1, *angles)


@pytest.mark.parametrize("attr_id, value", [
    ("FF", 35), ("SHO", 1), ("BLI", 99), ("FOR", 115), ("NDP", 7), ("INT", 13),
])
def test_plausible_without_steps(attr_id, value):
    """No check of steps: a value no multiple of 10 is still one (O-4)."""
    assert settings.plausible(attr_id, value, 1080, 1090)


@pytest.mark.parametrize("angles, taken, refused", [
    ((2520, 2530), [90, 91, 1080, 2520, 2525, 2530], [89, 0, 2531, 2540]),
    ((900, None), [90, 450, 900], [89, 0, 901, 1080, 1090]),
    ((1080, 1090), [90, 1080, 1085, 1090], [89, 0, 1091, 2520]),
], ids=["direct-drive", "up-to-900", "csl-elite"])
def test_plausible_steering_angle(angles, taken, refused):
    """90° up to what the wheelbase has: the value it shows for Auto (also
    taken itself, as Auto), or the largest angle of one without Auto; 0
    (Auto as the app keeps it) is never what the driver shows."""
    for value in taken:
        assert settings.plausible("SEN", value, *angles), value
    for value in refused:
        assert not settings.plausible("SEN", value, *angles), value


@pytest.mark.parametrize("value", [True, False, 70.0, "70", None, b"70"])
def test_plausible_only_a_whole_number(value):
    assert not settings.plausible("FF", value, 1080, 1090)
    assert not settings.plausible("SEN", value, 1080, 1090)


@pytest.mark.parametrize("attr_id", ["SLOT", "XYZ", "", "ff", None])
def test_plausible_unknown_setting(attr_id):
    assert not settings.plausible(attr_id, 50, 1080, 1090)


@pytest.mark.parametrize("angles", [(None, None), (True, None), ("1080", None)])
def test_plausible_steering_angle_without_a_range(angles):
    """Without a largest angle nothing is taken for the steering angle."""
    assert not settings.plausible("SEN", 900, *angles)


def test_compare_two_sets_of_values():
    first = {"SHO": 40, "FF": 70, "SEN": 900}
    second = {"FF": 85, "SEN": 900, "DPR": 0}
    differ, same = compare(first, second)
    assert differ == [c for a in (s["id"] for s in SETTINGS) for c in
                      [("FF", 70, 85), ("SHO", 40, None), ("DPR", None, 0)]
                      if c[0] == a]
    assert same == 1
    assert compare(first, dict(first)) == ([], 3)
    assert compare({}, {}) == ([], 0)
