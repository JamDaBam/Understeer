"""Sections of menus, used again instead of made anew.

GTK (4.22 at least) never lets go of a section of a menu it showed: with
every menu built anew it kept another one with all its items, about 0.8 KB
for each item. So a section goes back to the spare ones once the button it
was for is gone, empty, and the next menu takes it from there.
"""
from gi.repository import Gio

_spare = []


def menu_section(button, name):
    """The empty section called name for the menu of button: always the same
    one for the same button, so take the old menu off the button first."""
    if not hasattr(button, "menu_sections"):
        sections = button.menu_sections = {}
        button.weak_ref(_give_back, sections)
    section = button.menu_sections.get(name)
    if section is None:
        section = _spare.pop() if _spare else Gio.Menu()
        button.menu_sections[name] = section
    section.remove_all()
    return section


def _give_back(sections):
    for section in sections.values():
        section.remove_all()
        _spare.append(section)
    sections.clear()
