import pytest

from understeer import i18n, settings
from understeer.settings import (ADVANCED_GROUPS, SETTINGS, SETTINGS_BY_ID, SIM_DEFAULTS,
                                 TABS, changes, format_value)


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
