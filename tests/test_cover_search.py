"""The file of a SteamGridDB cover download: a path of its own for each
download, taken as the cover only while it is the file the download made
(safe_files.target_identity()), taken away afterwards in any case, never
another file there under its name. Only local files made here; no
network, no hardware, no config written."""
import errno
import logging
import os
import pathlib
import re
import types

import pytest

pytest.importorskip("gi")
from understeer import config, device, display, games, leds, safe_files, steamgriddb  # noqa: E402
from understeer.ui import cover_search, games_page, tasks  # noqa: E402

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning:gi.events")

NAME = re.compile(r"^steamgriddb-[0-9a-f]{32}\.png$")


class _Place:
    """COVER_DIR (covers), the config folder (config: never made) and every
    safe_files.write_file() (writes; only below COVER_DIR, else refused)."""

    def __init__(self, tmp_path):
        self.covers = tmp_path / "cache" / "covers"
        self.config = tmp_path / "config"
        self.writes = []

    def nothing_else(self):
        """Nothing written but the downloads' files, no config folder made."""
        return (not self.config.exists()
                and all(p.parent == self.covers for p in self.writes))


@pytest.fixture
def place(tmp_path, monkeypatch):
    """Downloads in tmp_path; config there too, never written; network,
    hardware and every other writing refused (AssertionError, nothing
    forwarded)."""
    here = _Place(tmp_path)
    cfg = here.config / "Understeer"
    for name, value in {"CONFIG_DIR": cfg, "GAMES_FILE": cfg / "settings" / "games.json",
                        "APP_SETTINGS_FILE": cfg / "settings" / "app.json",
                        "SLOT_NAMES_FILE": cfg / "settings" / "slot_names.json",
                        "AXES_FILE": cfg / "settings" / "axes.json",
                        "CUSTOM_COVER_DIR": cfg / "covers",
                        "COVER_DIR": here.covers}.items():
        monkeypatch.setattr(config, name, value)

    def refused(what):
        def spy(*_args, **_kwargs):
            raise AssertionError(f"test: {what} called")
        return spy
    for module, name in ((device, "write_values"), (device, "write_tuning"),
                         (leds, "_write"), (display, "write"),
                         (games, "download_cover"), (steamgriddb, "fetch"),
                         (steamgriddb, "search"), (steamgriddb, "covers"),
                         (steamgriddb, "find_cover"), (safe_files, "write_new_file"),
                         (config, "write_import_file"), (config, "set_setting"),
                         (config, "save_games")):
        monkeypatch.setattr(module, name, refused(f"{module.__name__}.{name}"))
    real_write = safe_files.write_file

    def write_file(path, data):
        path = pathlib.Path(path)
        here.writes.append(path)
        if path.parent != here.covers:
            raise AssertionError(f"test: {path} written")
        return real_write(path, data)
    monkeypatch.setattr(safe_files, "write_file", write_file)
    monkeypatch.setattr(cover_search, "saved_key", lambda: "test-key")
    return here


def _fetching(monkeypatch, pictures):
    """steamgriddb.fetch() giving pictures[url] (bytes), nothing else."""
    asked = []

    def fetch(url, *_args, **_kwargs):
        asked.append(url)
        return pictures[url]
    monkeypatch.setattr(steamgriddb, "fetch", fetch)
    return asked


def _run(work, done):
    """As tasks.in_thread(), here and now: done(result, error)."""
    try:
        result, error = work(), None
    except steamgriddb.Error as e:
        result, error = None, e
    done(result, error)


class _Window:
    def __init__(self):
        self.notes = []

    def _notify(self, text):
        self.notes.append(text)


class _Stack:
    def __init__(self):
        self.shown = []

    def set_visible_child_name(self, name):
        self.shown.append(name)


class _Covers:
    """set_cover(game, path, ...) as a Games page has it: each call noted
    with the bytes at path then (game id, path, bytes); answers answer
    (True, False, or an exception to raise)."""

    def __init__(self, answer=True):
        self.answer, self.calls = answer, []

    def __call__(self, game, path, quiet=False, steamgriddb=None):
        self.calls.append((game["game"], path, pathlib.Path(path).read_bytes()))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def _search(monkeypatch, game_id="custom:a", set_cover=None):
    """(CoverSearch for game_id, no dialog, its page, the downloads started
    as (work, done), the games it went on to)."""
    page = types.SimpleNamespace(retired=False, window=_Window(),
                                 set_cover=set_cover or _Covers())
    search = object.__new__(cover_search.CoverSearch)
    game = {"game": game_id, "name": game_id}
    search.page, search.game, search.queue, search.index = page, game, [game], 0
    search._closed = False
    went_on, started = [], []
    search._next = lambda: went_on.append(game_id)
    monkeypatch.setattr(cover_search, "in_thread", lambda work, done: started.append((work, done)))
    return search, page, started, went_on


def _choose(search, url, stack=None):
    search._choose({"url": url}, stack or _Stack(), {"id": 7})


def _page(monkeypatch, listed=True):
    """(a Games page, none of its widgets, the downloads started as (work,
    done)); its set_cover() a _Covers that gives the game the cover."""
    page = object.__new__(games_page.GamesPage)
    page.window = _Window()
    page.retired = page.replaced = False
    page._downloading, page._failed, page._search = set(), set(), None
    page.covers, page.refreshed = {}, []
    page._listed = lambda game: listed
    page._cover_file = lambda game: page.covers.get(game["game"])
    page.refresh = lambda: page.refreshed.append(True)
    covers = _Covers()

    def set_cover(game, path, quiet=False, steamgriddb=None):
        if covers(game, path, quiet, steamgriddb):
            page.covers[game["game"]] = path
            return True
        return False
    page.set_cover, page.set_covers = set_cover, covers
    started = []
    monkeypatch.setattr(tasks, "in_thread",
                        lambda work, done, expected=(): started.append((work, done)))
    monkeypatch.setattr(steamgriddb, "find_cover",
                        lambda name, key, **_kw: f"https://test.invalid/{name}.png")
    return page, started


def _put_theirs(path, data=b"someone else's"):
    """Another file under path's name (made next to it, then renamed)."""
    other = path.with_name(path.name + ".theirs")
    other.write_bytes(data)
    os.replace(other, path)


# -- own_file(), is_own(), remove_own() -----------------------------------------
def test_an_own_unchanged_file_is_taken_away(place):
    place.covers.mkdir(parents=True)
    path = place.covers / "steamgriddb-x.png"
    path.write_bytes(b"ours")
    seen, made = cover_search.own_file(path)
    st = os.lstat(path)
    assert seen == path
    assert made == (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    assert cover_search.is_own(path, made)
    cover_search.remove_own(path, made)
    assert not os.path.lexists(path)
    cover_search.remove_own(path, made)                 # gone already: nothing


def test_a_file_of_someone_else_under_its_name_is_kept(place, caplog):
    place.covers.mkdir(parents=True)
    path = place.covers / "steamgriddb-x.png"
    path.write_bytes(b"ours")
    _path, made = cover_search.own_file(path)
    _put_theirs(path)
    assert not cover_search.is_own(path, made)
    with caplog.at_level(logging.WARNING, logger="understeer.steamgriddb"):
        cover_search.remove_own(path, made)
    assert path.read_bytes() == b"someone else's"
    assert any("isn't the one this download made" in m for m in caplog.messages)


@pytest.mark.parametrize("field", ["size", "mtime_ns", "ctime_ns"])
def test_an_inode_number_given_again_isnt_taken_as_ours(place, monkeypatch, field):
    """Someone else's file there with the device and inode number ours
    had (as a number freed may be given again at once; told here by
    os.lstat()), but another size or time: neither used nor deleted."""
    place.covers.mkdir(parents=True)
    path = place.covers / "steamgriddb-x.png"
    path.write_bytes(b"ours")
    _path, made = cover_search.own_file(path)
    _put_theirs(path)
    real_lstat = os.lstat
    dev, ino, size, mtime, ctime = made
    told = {"size": size, "mtime_ns": mtime, "ctime_ns": ctime}
    told[field] += 1

    def lstat(p, *args, **kwargs):
        st = real_lstat(p, *args, **kwargs)
        if pathlib.Path(p) != path:
            return st
        return types.SimpleNamespace(st_mode=st.st_mode, st_dev=dev, st_ino=ino,
                                     st_size=told["size"], st_mtime_ns=told["mtime_ns"],
                                     st_ctime_ns=told["ctime_ns"])
    with monkeypatch.context() as m:
        m.setattr(os, "lstat", lstat)
        assert os.lstat(path).st_ino == ino                 # as if given again
        assert not cover_search.is_own(path, made)
        cover_search.remove_own(path, made)
    assert path.read_bytes() == b"someone else's"


@pytest.mark.parametrize("there", ["nothing-then-a-file", "symlink", "fifo", "folder",
                                   "symlink-instead"])
def test_without_a_known_identity_nothing_is_taken_away(place, tmp_path, caplog, there):
    """own_file() saw no regular file (nothing, a symlink, a FIFO, a
    folder), or a symlink is there instead: nothing used or deleted,
    nothing followed."""
    place.covers.mkdir(parents=True)
    path = place.covers / "steamgriddb-x.png"
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    if there == "symlink":
        path.symlink_to(outside)
    elif there == "fifo":
        os.mkfifo(path)
    elif there == "folder":
        path.mkdir()
    elif there == "symlink-instead":
        path.write_bytes(b"ours")
    _path, made = cover_search.own_file(path)
    assert (made is None) == (there != "symlink-instead")
    if there == "nothing-then-a-file":
        path.write_bytes(b"someone else's")
    elif there == "symlink-instead":
        path.unlink()
        path.symlink_to(outside)
    with caplog.at_level(logging.WARNING, logger="understeer.steamgriddb"):
        assert not cover_search.is_own(path, made)
        cover_search.remove_own(path, made)
    assert os.path.lexists(path) and outside.read_bytes() == b"outside"
    assert caplog.messages and all("kept" in m for m in caplog.messages)


# -- a path of its own for each download ------------------------------------------
def test_each_download_has_a_path_of_its_own(place, monkeypatch):
    """Both ways (the cover search, a Games page): a new name with 128
    random bits each time, also for the same game and picture."""
    url = "https://test.invalid/c.png"
    _fetching(monkeypatch, {url: b"picture", "https://test.invalid/A.png": b"picture"})
    search, _page_of_search, started, _went_on = _search(monkeypatch)
    _choose(search, url)
    _choose(search, url)
    page, page_started = _page(monkeypatch)
    game = {"game": "custom:a", "name": "A"}
    page._download(game)
    page._downloading.clear()                           # asked again for the same game
    page._download(game)
    paths = [work()[-2] for work, _done in started + page_started]
    assert len(paths) == 4 and len(set(paths)) == 4
    assert all(p.parent == place.covers and NAME.match(p.name) for p in paths)
    assert all(p.read_bytes() == b"picture" for p in paths)
    assert place.nothing_else()


@pytest.mark.parametrize("way", ["cover-search", "games-page"])
def test_overlapping_downloads_keep_to_their_own_files(place, monkeypatch, way):
    """Two downloads (two games, pictures of the same kind) both written
    before either is taken: each game gets its own picture, each file
    goes."""
    pictures = {"https://test.invalid/A.png": b"picture of A",
                "https://test.invalid/B.png": b"picture of B"}
    _fetching(monkeypatch, pictures)
    if way == "cover-search":
        covers = _Covers()
        first, _p, started, _w = _search(monkeypatch, "custom:A", covers)
        _choose(first, "https://test.invalid/A.png")
        second, _p, more, _w = _search(monkeypatch, "custom:B", covers)
        _choose(second, "https://test.invalid/B.png")
        started += more
    else:
        page, started = _page(monkeypatch)
        covers = page.set_covers
        page._download({"game": "custom:A", "name": "A"})
        page._download({"game": "custom:B", "name": "B"})
    results = [work() for work, _done in started]
    for (_work, done), result in reversed(list(zip(started, results))):
        done(result, None)
    assert sorted((game, data) for game, _path, data in covers.calls) == [
        ("custom:A", b"picture of A"), ("custom:B", b"picture of B")]
    assert os.listdir(place.covers) == []
    assert place.nothing_else()


@pytest.mark.parametrize("taken", ["file", "symlink"])
def test_a_name_taken_is_never_written_over(place, tmp_path, monkeypatch, caplog, taken):
    """The first name drawn is taken (a file or a symlink there): another
    one is drawn, what is there stays as it is."""
    place.covers.mkdir(parents=True)
    names = iter(["a" * 32, "b" * 32])
    monkeypatch.setattr(cover_search, "secrets",
                        types.SimpleNamespace(token_hex=lambda n: next(names)))
    first = place.covers / f"steamgriddb-{'a' * 32}.png"
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    there = first
    if taken == "symlink":
        there.symlink_to(outside)
    else:
        there.write_bytes(b"someone else's")
    url = "https://test.invalid/c.png"
    _fetching(monkeypatch, {url: b"picture"})
    covers = _Covers()
    search, _page_of_search, started, _went_on = _search(monkeypatch, set_cover=covers)
    _choose(search, url)
    with caplog.at_level(logging.WARNING, logger="understeer.steamgriddb"):
        _run(*started[0])
    [(_game, path, data)] = covers.calls
    assert pathlib.Path(path).name == f"steamgriddb-{'b' * 32}.png" and data == b"picture"
    assert os.listdir(place.covers) == [there.name]
    if taken == "symlink":
        assert os.readlink(there) == str(outside) and outside.read_bytes() == b"outside"
    else:
        assert there.read_bytes() == b"someone else's"
    assert any("Name for a downloaded picture taken" in m for m in caplog.messages)
    assert place.nothing_else()


@pytest.mark.parametrize("foreign", ["file", "symlink"])
def test_a_foreign_part_file_is_left_alone(place, tmp_path, monkeypatch, caplog, foreign):
    """A .part entry under the name of the first draw (a file or a symlink)
    isn't the download's: that name is used, safe_files.write_file() makes its
    own temporary file, and the entry stays as it is."""
    place.covers.mkdir(parents=True)
    draws = []

    def token_hex(n):
        draws.append(n)
        return "a" * 32
    monkeypatch.setattr(cover_search, "secrets", types.SimpleNamespace(token_hex=token_hex))
    final = place.covers / f"steamgriddb-{'a' * 32}.png"
    part = final.with_name(final.name + ".part")
    outside = tmp_path / "outside"
    outside.write_bytes(b"outside")
    if foreign == "symlink":
        part.symlink_to(outside)
    else:
        part.write_bytes(b"someone else's")
    url = "https://test.invalid/c.png"
    _fetching(monkeypatch, {url: b"picture"})
    listings = []

    class _Seen(_Covers):
        def __call__(self, game, path, quiet=False, steamgriddb=None):
            # the folder as it is while the finished picture is there
            listings.append(sorted(os.listdir(pathlib.Path(path).parent)))
            return super().__call__(game, path, quiet=quiet, steamgriddb=steamgriddb)

    covers = _Seen()
    search, _page_of_search, started, _went_on = _search(monkeypatch, set_cover=covers)
    _choose(search, url)
    with caplog.at_level(logging.WARNING, logger="understeer.steamgriddb"):
        _run(*started[0])
    # The first name is used: no second draw, the picture there as made
    assert draws == [16]
    [(_game, path, data)] = covers.calls
    assert pathlib.Path(path) == final and data == b"picture"
    # Only the picture and the foreign entry: no temporary file of ours left
    assert listings == [sorted([final.name, part.name])]
    # The picture is taken away afterwards, the foreign entry stays as it is
    assert os.listdir(place.covers) == [part.name]
    if foreign == "symlink":
        assert part.is_symlink() and os.readlink(part) == str(outside)
        assert outside.read_bytes() == b"outside"
    else:
        assert not part.is_symlink() and part.read_bytes() == b"someone else's"
    assert not any("Name for a downloaded picture taken" in m for m in caplog.messages)
    assert place.nothing_else()


@pytest.mark.parametrize("way", ["cover-search", "games-page"])
def test_no_free_name_downloads_nothing(place, monkeypatch, way):
    """Every name drawn taken: nothing fetched or written, the download
    fails as one that can't be saved."""
    place.covers.mkdir(parents=True)
    monkeypatch.setattr(cover_search, "secrets",
                        types.SimpleNamespace(token_hex=lambda n: "a" * 32))
    taken = place.covers / f"steamgriddb-{'a' * 32}.png"
    taken.write_bytes(b"someone else's")
    asked = _fetching(monkeypatch, {})
    if way == "cover-search":
        stack = _Stack()
        search, page, started, went_on = _search(monkeypatch)
        _choose(search, "https://test.invalid/c.png", stack)
        _run(*started[0])
        assert stack.shown == ["busy", "covers"] and went_on == []
        assert page.window.notes == [cover_search._("Could not save the picture")]
        assert page.set_cover.calls == []
    else:
        page, started = _page(monkeypatch)
        page._download({"game": "custom:a", "name": "A"})
        _run(*started[0])
        assert page.set_covers.calls == [] and page._failed == {"custom:a"}
    assert asked == [] and place.writes == []
    assert os.listdir(place.covers) == [taken.name]
    assert taken.read_bytes() == b"someone else's"


# -- the file checked again before it is used -------------------------------------
@pytest.mark.parametrize("way", ["cover-search", "games-page"])
def test_a_file_changed_after_the_download_isnt_used(place, monkeypatch, caplog, way):
    """Someone else's file under the name before the download is taken:
    not given to set_cover(), no cover, not told as set; that file
    stays."""
    url = "https://test.invalid/A.png"
    _fetching(monkeypatch, {url: b"picture"})
    if way == "cover-search":
        stack = _Stack()
        search, page, started, went_on = _search(monkeypatch)
        _choose(search, url, stack)
        covers = page.set_cover
    else:
        page, started = _page(monkeypatch)
        page._download({"game": "custom:a", "name": "A"})
        covers = page.set_covers
    [(work, done)] = started
    result = work()
    path = result[-2]
    _put_theirs(path)
    with caplog.at_level(logging.WARNING):
        done(result, None)
    assert covers.calls == []
    assert path.read_bytes() == b"someone else's"
    assert any("not used: it isn't the one this download made" in m
               for m in caplog.messages)
    if way == "cover-search":
        assert stack.shown == ["busy", "covers"] and went_on == []
        assert page.window.notes == [cover_search._("Could not save the picture")]
    else:
        assert page.covers == {} and page._failed == {"custom:a"}
    assert place.nothing_else()


# -- the file taken away in any case ----------------------------------------------
@pytest.mark.parametrize("answer", ["set", "not-set", "raises"])
@pytest.mark.parametrize("way", ["cover-search", "games-page"])
def test_the_file_goes_whatever_set_cover_did(place, monkeypatch, way, answer):
    """set_cover() took it, refused it or raised: the file this download
    made goes all the same; what set_cover() raised isn't hidden."""
    url = "https://test.invalid/A.png"
    _fetching(monkeypatch, {url: b"picture"})
    reply = {"set": True, "not-set": False, "raises": RuntimeError("test: broken")}[answer]
    if way == "cover-search":
        stack = _Stack()
        search, page, started, went_on = _search(monkeypatch, set_cover=_Covers(reply))
        _choose(search, url, stack)
    else:
        page, started = _page(monkeypatch)
        page.set_covers.answer = reply
        page._download({"game": "custom:a", "name": "A"})
    [(work, done)] = started
    result = work()
    if answer == "raises":
        with pytest.raises(RuntimeError, match="test: broken"):
            done(result, None)
    else:
        done(result, None)
    assert os.listdir(place.covers) == []
    if way == "cover-search":
        assert went_on == (["custom:a"] if answer == "set" else [])
        if answer == "not-set":
            assert stack.shown == ["busy", "covers"]
    else:
        assert (page.covers != {}) == (answer == "set")
    assert place.nothing_else()


def test_what_set_cover_raised_isnt_hidden_by_a_file_left(place, monkeypatch, caplog):
    """set_cover() raises and the file can't be deleted: that error comes
    through, the file left is logged."""
    url = "https://test.invalid/A.png"
    _fetching(monkeypatch, {url: b"picture"})
    search, _page_of_search, started, _went_on = _search(
        monkeypatch, set_cover=_Covers(RuntimeError("test: broken")))
    _choose(search, url)
    [(work, done)] = started
    result = work()

    def unlink(self, missing_ok=False):
        raise PermissionError(errno.EACCES, "test: not deleted")
    with monkeypatch.context() as m:
        m.setattr(pathlib.Path, "unlink", unlink)
        with caplog.at_level(logging.WARNING, logger="understeer.steamgriddb"):
            with pytest.raises(RuntimeError, match="test: broken"):
                done(result, None)
    assert result[-2].read_bytes() == b"picture"
    assert any("kept: test: not deleted" in m for m in caplog.messages)


def test_a_dialog_closed_takes_nothing_and_leaves_no_file(place, monkeypatch):
    url = "https://test.invalid/A.png"
    _fetching(monkeypatch, {url: b"picture"})
    stack = _Stack()
    search, page, started, went_on = _search(monkeypatch)
    _choose(search, url, stack)
    [(work, done)] = started
    result = work()
    search._closed = True
    done(result, None)
    assert page.set_cover.calls == [] and went_on == [] and page.window.notes == []
    assert stack.shown == ["busy"]
    assert os.listdir(place.covers) == []
    assert place.nothing_else()


@pytest.mark.parametrize("when", ["retired-before", "retired-meanwhile", "replaced"])
def test_a_page_retired_or_replaced_takes_nothing(place, monkeypatch, when):
    """A Games page retired (retire(): also after a partial import and the
    reload) or replaced: no download started from it, none taken by it;
    the file of one begun before goes."""
    url = "https://test.invalid/A.png"
    _fetching(monkeypatch, {url: b"picture"})
    page, started = _page(monkeypatch)
    game = {"game": "custom:a", "name": "A"}
    if when == "retired-before":
        page.retired = page.replaced = True
        page._retired = games_page.GamesPage._retired.__get__(page)
        page._download(game)
        assert started == []
        return
    page._download(game)
    [(work, done)] = started
    result = work()
    page.replaced = True
    page.retired = when == "retired-meanwhile"
    done(result, None)
    assert page.set_covers.calls == [] and page.covers == {} and page._failed == set()
    assert page.refreshed == []
    assert os.listdir(place.covers) == []
    assert place.nothing_else()


def test_the_cover_search_of_a_page_retired_meanwhile_takes_nothing(place, monkeypatch):
    """The Games page of the cover search retired while the picture was
    downloaded: its set_cover() refuses (as it is), the file goes."""
    url = "https://test.invalid/A.png"
    _fetching(monkeypatch, {url: b"picture"})
    page, _started = _page(monkeypatch)
    page.set_cover = games_page.GamesPage.set_cover.__get__(page)     # as it is
    stack = _Stack()
    search, _p, started, went_on = _search(monkeypatch)
    search.page = page
    _choose(search, url, stack)
    [(work, done)] = started
    result = work()
    page.retired = page.replaced = True
    done(result, None)
    assert went_on == [] and stack.shown == ["busy", "covers"]
    assert page.covers == {} and os.listdir(place.covers) == []
    assert place.nothing_else()


@pytest.mark.parametrize("way", ["cover-search", "games-page"])
def test_a_callback_never_run_leaves_only_its_file(place, monkeypatch, way):
    """The download done, its callback never run (e.g. the program ended):
    its file stays, nothing else; no file descriptor kept open for it."""
    url = "https://test.invalid/A.png"
    _fetching(monkeypatch, {url: b"picture"})
    if way == "cover-search":
        search, _page_of_search, started, _went_on = _search(monkeypatch)
        _choose(search, url)
    else:
        page, started = _page(monkeypatch)
        page._download({"game": "custom:a", "name": "A"})
    before = sorted(os.listdir("/proc/self/fd"))
    [(work, _done)] = started
    path = work()[-2]
    assert sorted(os.listdir("/proc/self/fd")) == before
    assert os.listdir(place.covers) == [path.name] and path.read_bytes() == b"picture"
    assert place.nothing_else()
