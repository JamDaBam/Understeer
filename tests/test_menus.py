"""Sections of menus used again (ui/menus.py)."""
import pytest

pytest.importorskip("gi")

from gi.repository import GObject  # noqa: E402

from understeer.ui import menus  # noqa: E402


class Button(GObject.Object):
    pass


@pytest.fixture(autouse=True)
def no_spare(monkeypatch):
    monkeypatch.setattr(menus, "_spare", [])


def test_a_button_keeps_its_sections_and_gets_them_empty():
    button = Button()
    first, other = menus.menu_section(button, "a"), menus.menu_section(button, "b")
    first.append("Item", None)
    other.append("Other", None)
    assert first is not other
    assert menus.menu_section(button, "a") is first and first.get_n_items() == 0
    assert other.get_n_items() == 1


def test_buttons_do_not_share_sections():
    one, two = Button(), Button()
    assert menus.menu_section(one, "a") is not menus.menu_section(two, "a")


def test_the_sections_of_a_button_gone_are_used_again():
    button = Button()
    sections = [menus.menu_section(button, name) for name in "ab"]
    sections[0].append("Item", None)
    button = None
    assert sorted(map(id, menus._spare)) == sorted(map(id, sections))
    assert sections[0].get_n_items() == 0
    other = Button()
    again = [menus.menu_section(other, name) for name in "abc"]
    assert again[0] in sections and again[1] in sections and again[2] not in sections
    assert menus._spare == []
