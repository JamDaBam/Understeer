"""Searching the saved presets by name and folder."""
import pytest

from understeer import preset_search

GROUPS = [
    (None, [("GT3 Endurance", "gt3"), ("Straße", "road")]),
    ("BeamNG", [("Drift", "drift"), ("Rock Crawling", "crawl")]),
    ("Rally", []),
]


def names(text):
    return {folder: [name for name, _path in shown]
            for folder, shown, _total in preset_search.matching(GROUPS, text)}


@pytest.mark.parametrize("text", ["", "  ", "\t"])
def test_without_text_everything_is_shown(text):
    assert preset_search.matching(GROUPS, text) == [
        (folder, presets, len(presets)) for folder, presets in GROUPS]


@pytest.mark.parametrize("text, found", [
    ("gt3", {None: ["GT3 Endurance"]}),
    ("STRASSE", {None: ["Straße"]}),
    ("rock", {"BeamNG": ["Rock Crawling"]}),
    # Every word, in any order, also spread over preset and folder
    ("endurance gt3", {None: ["GT3 Endurance"]}),
    ("drift beamng", {"BeamNG": ["Drift"]}),
    ("gt3 drift", {}),
    # A folder found by its name shows all of its presets
    ("beam", {"BeamNG": ["Drift", "Rock Crawling"]}),
    # ... and an empty one itself
    ("rally", {"Rally": []}),
    # No match across the end of the name and the folder
    ("driftbeam", {}),
    ("nothing like it", {}),
])
def test_matches(text, found):
    assert names(text) == found


def test_the_whole_number_of_a_folder_is_kept():
    """The folder is asked about before it is deleted: with all it holds,
    not with what the search shows."""
    (folder, shown, total), = preset_search.matching(GROUPS, "crawling")
    assert (folder, len(shown), total) == ("BeamNG", 1, 2)


def test_the_groups_stay_as_they_were():
    before = [(folder, list(presets)) for folder, presets in GROUPS]
    preset_search.matching(GROUPS, "drift")
    assert GROUPS == before


def test_found_by_note():
    notes = {"a.json": "Porsche,\nwet track"}
    groups = [(None, [("Daily", "a.json"), ("Drift", "b.json")])]
    assert preset_search.matching(groups, "WET", notes) == [(None, [("Daily", "a.json")], 2)]
    assert preset_search.matching(groups, "daily porsche", notes) == [(None, [("Daily", "a.json")], 2)]
    assert preset_search.matching(groups, "wet") == []
