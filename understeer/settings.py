"""The wheelbase settings shown in the app, without depending on GTK."""
from .i18n import _, N_

# ---------------------------------------------------------------------------
# Settings
#
# Each entry describes one sysfs attribute. "kind" is "slider" or "choice";
# "icon" is a symbolic icon name shown on its tile.
# Sliders may have a "unit", a "fmt" function for special values and a
# "step": hid-fanatecff keeps some values in steps of 10 only, rounding
# down what is written; choices list (value, label) pairs.
# ---------------------------------------------------------------------------
# Views in the header bar.
VIEWS = [
    ("tuning",   N_("Tuning"),  "understeer-steering-symbolic"),
    ("presets",  N_("Presets"), "document-save-symbolic"),
    ("games",    N_("Games"),   "applications-games-symbolic"),
    ("diagnostics", N_("Diagnostics"), "applications-engineering-symbolic"),
]

# Tabs of the Tuning view; each setting's "page" is one of them.
TABS = [
    ("steering", N_("Steering & Force Feedback")),
    ("feel",     N_("Wheel Feel")),
    ("pedals",   N_("Pedals & Paddles")),
]

# Groups that are rarely changed: folded away, with their values in one line.
ADVANCED_GROUPS = {"Signal"}


def _fmt_drift(v):
    if v == 0:
        return _("Off")
    if v < 0:
        return _("Counter-steer {n}").format(n=-v)
    return _("Centering +{n}").format(n=v)


def _fmt_brake_led(v):
    if v == 0:
        return _("Off")
    if v >= 101:
        return _("Always on")
    return f"{v} %"


SETTINGS = [
    # --- Steering --------------------------------------------------------
    # hi: the largest angle of any wheelbase (direct drive); the slider
    # goes as far as the connected one allows (device.steering_range).
    # auto: 0 stands for Auto, the wheelbase's whole range.
    dict(id="SEN", icon="understeer-steering-symbolic",
         page="steering", group=N_("Rotation"),
         label=N_("Steering Angle"), lo=90, hi=2520, unit="°", auto=True, step=10,
         desc=N_("Total wheel rotation in degrees. Auto uses the maximum "
                 "range of the wheelbase."),
         quick=[540, 720, 900, 1080]),
    dict(id="FF", icon="power-profile-performance-symbolic",
         page="steering", group=N_("Force Feedback"),
         label=N_("Force Feedback Strength"), lo=0, hi=100, unit="%",
         desc=N_("Master force feedback output of the wheelbase.")),
    dict(id="FOR", icon="weather-windy-symbolic",
         page="steering", group=N_("Force Feedback"),
         label=N_("Force Effects"), lo=0, hi=120, unit="%", step=10,
         desc=N_("Strength of constant-force effects, the core of the game's "
                 "force feedback.")),
    dict(id="SPR", icon="object-rotate-left-symbolic",
         page="steering", group=N_("Force Feedback"),
         label=N_("Spring Effects"), lo=0, hi=120, unit="%", step=10,
         desc=N_("Strength of centering spring effects sent by the game.")),
    dict(id="DPR", icon="weather-fog-symbolic",
         page="steering", group=N_("Force Feedback"),
         label=N_("Damper Effects"), lo=0, hi=120, unit="%", step=10,
         desc=N_("Strength of damper effects sent by the game.")),
    dict(id="FFS", icon="view-sort-ascending-symbolic",
         page="steering", group=N_("Signal"),
         label=N_("Force Feedback Scaling"), kind="choice",
         choices=[(0, N_("Linear")), (1, N_("Peak"))],
         desc=N_("Linear keeps a constant taper. Peak scales to the strongest "
                 "force (default).")),
    dict(id="FEI", icon="display-brightness-symbolic",
         page="steering", group=N_("Signal"),
         label=N_("Force Effect Intensity"), lo=0, hi=100, unit="%", step=10,
         desc=N_("Filters the force feedback signal. Higher values give "
                 "sharper details.")),
    dict(id="INT", icon="view-continuous-symbolic",
         page="steering", group=N_("Signal"),
         label=N_("Interpolation Filter"), lo=0, hi=20,
         desc=N_("Smooths between force feedback updates. 0 turns it off.")),
    # --- Wheel feel ------------------------------------------------------
    dict(id="NDP", icon="weather-overcast-symbolic",
         page="feel", group=N_("Natural Feel"),
         label=N_("Natural Damper"), lo=0, hi=100, unit="%",
         desc=N_("Mechanical damping added by the wheelbase itself, "
                 "independent of the game.")),
    dict(id="NFR", icon="list-drag-handle-symbolic",
         page="feel", group=N_("Natural Feel"),
         label=N_("Natural Friction"), lo=0, hi=100, unit="%",
         desc=N_("Mechanical friction added by the wheelbase itself, "
                 "independent of the game.")),
    dict(id="NIN", icon="media-playlist-repeat-symbolic",
         page="feel", group=N_("Natural Feel"),
         label=N_("Natural Inertia"), lo=0, hi=100, unit="%",
         desc=N_("Mechanical inertia added by the wheelbase itself, "
                 "independent of the game.")),
    dict(id="SHO", icon="audio-volume-high-symbolic",
         page="feel", group=N_("Effects"),
         label=N_("Wheel Vibration"), lo=0, hi=100, unit="%", step=10,
         desc=N_("Strength of the rumble on curbs and impacts.")),
    dict(id="DRI", icon="object-flip-horizontal-symbolic",
         page="feel", group=N_("Effects"),
         label=N_("Drift Mode"), lo=-5, hi=3, fmt=_fmt_drift,
         desc=N_("Negative values help with counter-steering, positive values "
                 "add centering force. 0 turns it off.")),
    # --- Pedals ----------------------------------------------------------
    dict(id="brF", icon="understeer-pedals-symbolic",
         page="pedals", group=N_("Load Cell Brake"),
         label=N_("Brake Force"), lo=0, hi=100, unit="%", step=10,
         desc=N_("Pedal stiffness. Higher values need more force for full "
                 "braking. Requires a load cell brake.")),
    dict(id="BLI", icon="weather-clear-symbolic",
         page="pedals", group=N_("Load Cell Brake"),
         label=N_("Brake Level Indicator"), lo=0, hi=101, fmt=_fmt_brake_led,
         desc=N_("Brake force at which the LED lights up.")),
    dict(id="FUL", icon="audio-volume-overamplified-symbolic",
         page="pedals", group=N_("Vibration"),
         label=N_("FullForce"), lo=0, hi=100, unit="%",
         desc=N_("Pedal vibration routed through the wheel motor. Requires a "
                 "game with FullForce support.")),
    # --- Paddles ---------------------------------------------------------
    dict(id="ACP", icon="view-dual-symbolic",
         page="pedals", group=N_("Analogue Paddles"),
         label=N_("Paddle Mode"), kind="choice",
         choices=[(1, N_("Clutch Bite Point (CbP)")),
                  (2, N_("Clutch / Handbrake (CH)")),
                  (3, N_("Brake / Throttle (Bt)")),
                  (4, N_("Analogue Axes (AnA)"))],
         desc=N_("How the analogue clutch paddles behave. Read-only on wheels "
                 "with a physical mode switch.")),
]
SETTINGS_BY_ID = {s["id"]: s for s in SETTINGS}

SIM_DEFAULTS = {"SEN": 900, "FF": 70, "FOR": 100, "SPR": 0, "DPR": 0,
                "SHO": 80, "FFS": 1, "FEI": 30, "INT": 0}

SLOTS = 5       # slots the driver can switch to
MAX_SLOT = 15   # the device reports the slot in 4 bits; Auto is reported as 0


# What hid-fanatecff takes for each setting, in the units its files show
# (FTEC_TUNING_ATTRS of its hid-ftec.h, 0.3.0): {id: (lowest, highest)}.
# The driver checks this only when a value is written; what it shows is
# its copy as the wheelbase reported it, unchecked, so a value read is
# looked at against it (plausible()). Apart from lo/hi above, which are
# what the tiles offer. The highest steering angle depends on the
# wheelbase (its max_range): None here, see plausible().
DRIVER_LIMITS = {
    "SEN": (90, None), "FF": (0, 100), "SHO": (0, 100), "BLI": (0, 101),
    "FFS": (0, 1), "DRI": (-5, 3), "FOR": (0, 120), "SPR": (0, 120),
    "DPR": (0, 120), "NDP": (0, 100), "NFR": (0, 100), "brF": (0, 100),
    "FEI": (0, 100), "ACP": (1, 4), "INT": (0, 20), "NIN": (0, 100),
    "FUL": (0, 100),
}


def plausible(attr_id, value, angle_max, angle_auto):
    """Whether value, read from the driver as it shows it (before Auto of
    the steering angle becomes 0 in the app), is one the driver takes for
    attr_id (DRIVER_LIMITS). The steering angle goes up to what the
    wheelbase has: angle_auto, the value it shows for Auto, or angle_max
    on one without Auto (device.steering_range()); angle_auto itself is
    Auto. Not checked: steps (multiples of 10), which differ between
    drivers. Anything else, also an unknown id, is not plausible: nothing
    is taken for valid by cutting or a default."""
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    limits = DRIVER_LIMITS.get(attr_id)
    if limits is None:
        return False
    lowest, highest = limits
    if attr_id == "SEN":
        if angle_auto is not None and value == angle_auto:
            return True
        highest = angle_auto if angle_auto is not None else angle_max
        if isinstance(highest, bool) or not isinstance(highest, int):
            return False
    return lowest <= value <= highest


def fit_step(setting, value):
    """value as the wheelbase keeps it: in the steps of the setting,
    rounded down as hid-fanatecff does, e.g. 2356° as 2350°."""
    step = setting.get("step", 1)
    return value - value % step


def slider_position(setting, value, upper):
    """Where a tile's slider is put for value (SettingTile.set()), with
    upper the largest value the slider has now: (auto, position).

    auto: value is Auto (0 of a setting with "auto"); the slider then
    goes to its end, upper. Else the position is value in the steps of
    the setting (fit_step). The slider's Gtk.Adjustment still keeps the
    position within its range itself; that is left to GTK and not done
    here, so position can lie outside the slider's range. Whether the tile
    shows Auto or that end depends on whether the hardware has Auto."""
    auto = bool(setting.get("auto")) and value == 0
    return auto, (upper if auto else fit_step(setting, value))


def format_value(setting, v):
    """Human-readable value, e.g. "900°", "70 %", "Peak"."""
    if setting.get("kind") == "choice":
        labels = dict(setting["choices"])
        return _(labels[v]) if v in labels else str(v)
    fmt = setting.get("fmt")
    if fmt:
        return fmt(v)
    if setting.get("auto") and v == 0:
        return _("Auto")
    unit = setting.get("unit", "")
    return f"{v}{unit}" if unit == "°" else f"{v} {unit}".strip()


def changes(before, after):
    """[(attr id, value before or None, value after)] for the settings in
    after that differ from before, in the order of SETTINGS."""
    order = {s["id"]: i for i, s in enumerate(SETTINGS)}
    return sorted(((a, before.get(a), v) for a, v in after.items()
                   if before.get(a) != v),
                  key=lambda c: order.get(c[0], len(order)))


def compare(first, second):
    """Two sets of values next to each other: ([(attr id, value in first,
    value in second)] for the settings that differ, in the order of
    SETTINGS, None where one doesn't hold it; how many are the same)."""
    ids = [s["id"] for s in SETTINGS if s["id"] in first or s["id"] in second]
    differ = [(a, first.get(a), second.get(a)) for a in ids
              if first.get(a) != second.get(a)]
    return differ, len(ids) - len(differ)
