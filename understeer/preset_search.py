"""Searching the saved presets by their name and folder, without GTK."""
from .library_search import fold


def matching(groups, text):
    """The part of groups (config.list_presets_by_folder()) that text
    finds: [(folder, [(name, path)], how many are in the folder)]. Every
    word of text has to be in the name of the preset or of its folder,
    in any order and case. Folders without a match are left out, an empty
    folder is found by its name. Without text, everything."""
    words = fold(text).split()
    found = []
    for folder, presets in groups:
        where = fold(folder)
        shown = [(name, path) for name, path in presets
                 if _has(words, fold(name) + "\n" + where)]
        if shown or (not presets and _has(words, where)):
            found.append((folder, shown, len(presets)))
    return found


def _has(words, text):
    return all(word in text for word in words)
