"""The release notes in the metainfo file: for "What's New" in the app and
for the GitHub release.

The <releases> list of the metainfo file is the only place the changes
are written down. Translations are the same element again with xml:lang,
e.g. <li xml:lang="de">. Works without GTK.
"""
import pathlib
import re
import xml.etree.ElementTree as ET

from . import APP_ID, DATA_DIR

METAINFO = DATA_DIR / f"{APP_ID}.metainfo.xml"
_LANG = "{http://www.w3.org/XML/1998/namespace}lang"

# A released version: 1 to 4 numbers, e.g. 2.4.0, and maybe a test
# version of it, e.g. 2.4.0-beta.1. ASCII digits only, at most 6 each, as
# int() would also read other digits, spaces and "_"; any other suffix,
# e.g. -rc1 or the -3-gabc of a build from git, is no released version.
_VERSION = re.compile(r"([0-9]{1,6}(?:\.[0-9]{1,6}){0,3})(?:-beta\.([0-9]{1,6}))?",
                      re.ASCII)
_PARTS = 4


def plain_version(version):
    """"v1.8.1" -> "1.8.1"; a version from git like "v1.8.1-3-gabc" stays
    as it is apart from the "v", so it matches no release."""
    version = version.strip() if isinstance(version, str) else ""
    return version[1:] if version[:1] == "v" else version


def _root(path):
    """The root element of the metainfo file, or None if it can't be read."""
    try:
        return ET.parse(path or METAINFO).getroot()
    except (OSError, ET.ParseError):
        return None


def _releases(path):
    """The <release> elements, newest first."""
    root = _root(path)
    return [] if root is None else root.findall("releases/release")


def _release(version, path):
    for release in _releases(path):
        if release.get("version") == plain_version(version):
            return release
    return None


def has_notes(version, path=None):
    release = _release(version, path)
    return release is not None and release.find("description") is not None


def _blocks(release, language):
    """[(tag, text or [items])] of the description in language.

    An element counts for a language if it has that xml:lang; elements
    without xml:lang are English and used when nothing is translated.
    """
    description = release.find("description")
    if description is None:
        return []
    wanted = None
    if language and language != "en" and any(
            e.get(_LANG) == language for e in description.iter()):
        wanted = language

    def keep(e):
        return e.get(_LANG) == wanted

    blocks = []
    for e in description:
        if e.tag in ("ul", "ol"):
            items = ["".join(li.itertext()).strip()
                     for li in e.findall("li") if keep(li)]
            if items:
                blocks.append((e.tag, items))
        elif e.tag == "p" and keep(e):
            blocks.append(("p", "".join(e.itertext()).strip()))
    return blocks


def blocks(version, language=None, path=None):
    """[(tag, text or [items])] of the notes of version, e.g.
    [("ul", ["…", "…"])]; [] without notes."""
    release = _release(version, path)
    return _blocks(release, language) if release is not None else []


def release_date(version, path=None):
    """"2026-11-11" or None."""
    release = _release(version, path)
    return release.get("date") if release is not None else None


def versions_since(last, current, path=None):
    """Versions with notes after last up to current, newest first: what is
    new for someone who used last. Just current if last is unknown."""
    old, new = number(last) if last else None, number(current)
    found = []
    for release in _releases(path):
        version = release.get("version")
        if release.find("description") is None:
            continue
        this = number(version)
        if version == plain_version(current) or (
                old is not None and new is not None and this is not None
                and old < this <= new):
            found.append((this or (), version))
    return [v for _n, v in sorted(found, reverse=True)]


def all_versions(path=None):
    """Every version with notes, newest first."""
    return [r.get("version") for r in _releases(path)
            if r.find("description") is not None]


def latest(path=None):
    """The newest version with notes, e.g. for a build from git."""
    versions = all_versions(path)
    return versions[0] if versions else None


def markdown(version, path=None):
    """Notes of version in English as Markdown, for GitHub, or None.

    AppStream has no headings: a paragraph that doesn't end like a sentence,
    e.g. "Bug Fixes", is one."""
    release = _release(version, path)
    if release is None:
        return None
    parts = []
    for tag, content in _blocks(release, None):
        if tag == "p":
            heading = content and not content.endswith((".", "!", "?", ":"))
            parts.append("## " + content if heading else content)
        else:
            parts.append("\n".join(
                (f"{n}. " if tag == "ol" else "- ") + item
                for n, item in enumerate(content, 1)))
    return "\n\n".join(parts) or None


def number(version):
    """A key to order versions by, e.g. ((1, 9, 5, 0), 1, 0) of "1.9.5" or
    "v1.9.5", ((2, 4, 0, 0), 0, 1) of "2.4.0-beta.1"; None for anything
    else, e.g. "1.9.5-3-gabc" or "2.4.0-rc1".

    2.3.3 < 2.4.0-beta.1 < 2.4.0-beta.2 < 2.4.0 < 2.4.1: a stable release
    is newer than every beta of it. Missing numbers count as 0, so "2.0"
    is "2.0.0"."""
    match = _VERSION.fullmatch(plain_version(version))
    if match is None:
        return None
    parts = [int(n) for n in match[1].split(".")]
    parts += [0] * (_PARTS - len(parts))
    if match[2] is None:
        return tuple(parts), 1, 0
    return tuple(parts), 0, int(match[2])


def is_prerelease(version):
    """Whether version is a test version like "2.4.0-beta.1"."""
    key = number(version)
    return key is not None and key[1] == 0


def should_announce(current, last, used_before, path=None):
    """Whether to say once that Understeer was updated to current.

    last: the version that ran before (None if never recorded);
    used_before: whether Understeer has been used on this computer, so
    updating from a version that didn't record itself still counts.
    Only versions with notes are announced, not ones built from git, and
    not going back to an older version.
    """
    current = plain_version(current)
    if not has_notes(current, path):
        return False
    if last is None:
        return used_before
    old, new = number(last), number(current)
    if old is not None and new is not None:
        return new > old
    return plain_version(last) != current


def was_used(config_dir):
    """Whether Understeer has saved anything in config_dir yet."""
    config_dir = pathlib.Path(config_dir)
    return any(config_dir.glob("*.json")) or any(
        (config_dir / "settings").glob("*.json"))
