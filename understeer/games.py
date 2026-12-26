"""Steam games: installed games, their covers, which ones are running and
how Steam starts them.

Works without GTK. Steam can be installed in several ways (distribution
package, Flatpak, Snap) and keep games in several libraries, so all of
them are searched.
"""
import http.client
import logging
import os
import pathlib
import re
import struct
import time
import urllib.error
import urllib.request
from typing import NamedTuple

from . import USER_AGENT, fetch, safe_files
from .config import valid_shortcut
from .fetch import release

HOME = pathlib.Path.home()
STEAM_ROOTS = [
    HOME / ".local" / "share" / "Steam",            # most distributions
    HOME / ".steam" / "steam",                      # Debian/Ubuntu package
    HOME / ".steam" / "root",
    HOME / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
    HOME / "snap" / "steam" / "common" / ".local" / "share" / "Steam",
]
PROC = pathlib.Path("/proc")
# A game must be gone this long before showing up again counts as a new
# start: some launchers restart the game process, e.g. after an update check.
GONE_SECONDS = 10
SHOWN_SECONDS = 1.5     # how long it is still shown as running: two looks
log = logging.getLogger("understeer.games")
CDN_URLS = [
    "https://shared.steamstatic.com/store_item_assets/steam/apps/{appid}/{file}",
    "https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/{file}",
]
# Most bytes of a cover from Steam's servers: a limit for safety with much
# room, not a measured size
MAX_COVER = 20 * 1024 * 1024
# Seconds from the start of each try after which reading its cover stops;
# the timeout of each step on the network still comes on top, see fetch
COVER_DEADLINE = 30

# Steam installs these like games, but they aren't any.
TOOL_APPIDS = {"228980"}                            # Steamworks Common Redistributables
TOOL_NAMES = re.compile(r"^(Proton\b|Steam Linux Runtime|Steamworks Common|"
                        r"SteamVR|Steam Audio)", re.IGNORECASE)


def steam_id(appid):
    return f"steam:{appid}"


# ---------------------------------------------------------------------------
# Steam's text files (VDF / ACF)
# ---------------------------------------------------------------------------
_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])')


def parse_vdf(text):
    """Parse Valve's KeyValues text format into nested dicts."""
    root = {}
    stack = [root]
    key = None
    for m in _TOKEN.finditer(text):
        quoted, brace = m.groups()
        if brace == "{":
            child = {}
            stack[-1][key] = child
            stack.append(child)
            key = None
        elif brace == "}":
            if len(stack) > 1:
                stack.pop()
            key = None
        elif key is None:
            key = quoted.replace('\\"', '"').replace("\\\\", "\\")
        else:
            stack[-1][key] = quoted.replace('\\"', '"').replace("\\\\", "\\")
            key = None
    return root


def _read_vdf(path):
    try:
        return parse_vdf(pathlib.Path(path).read_text(encoding="utf-8",
                                                     errors="replace"))
    except OSError:
        return {}


# ---------------------------------------------------------------------------
# Installed games
# ---------------------------------------------------------------------------
def steam_roots():
    """Existing Steam installations, each listed once."""
    found = []
    for root in STEAM_ROOTS:
        try:
            real = root.resolve()
        except OSError:
            continue
        if (real / "steamapps").is_dir() and real not in found:
            found.append(real)
    return found


def library_folders(root):
    """Steam library folders of one installation, the installation first."""
    folders = [root]
    data = _read_vdf(root / "steamapps" / "libraryfolders.vdf")
    entries = data.get("libraryfolders") or data.get("LibraryFolders") or {}
    for key, value in entries.items():
        if isinstance(value, dict):             # current format
            path = value.get("path")
        elif key.isdigit():                     # old format: "1" "/path"
            path = value
        else:
            continue
        if path:
            folder = pathlib.Path(path)
            if folder not in folders:
                folders.append(folder)
    return folders


def is_tool(appid, name):
    return appid in TOOL_APPIDS or bool(TOOL_NAMES.match(name or ""))


def installed_games():
    """[(appid, name)] of all installed Steam games, sorted by name."""
    games = {}
    for root in steam_roots():
        for folder in library_folders(root):
            for acf in sorted((folder / "steamapps").glob("appmanifest_*.acf")):
                state = _read_vdf(acf).get("AppState", {})
                appid, name = state.get("appid"), state.get("name")
                if appid and name and not is_tool(appid, name):
                    games.setdefault(appid, name)
    return sorted(games.items(), key=lambda g: g[1].lower())


# ---------------------------------------------------------------------------
# Covers
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Starting games
# ---------------------------------------------------------------------------
MAX_SHORTCUTS = 4 * 1024 * 1024     # bytes of shortcuts.vdf: much room
MAX_SHORTCUT_DEPTH = 16
# Bytes of the values with a fixed size in Steam's binary files, by type
_BINARY_SIZES = {2: 4, 3: 4, 4: 4, 6: 4, 7: 8, 10: 8}


class Shortcut(NamedTuple):
    """A game that isn't from Steam, added there ("non-Steam game")."""
    appid: int      # 32 bits, given by Steam
    name: str
    exe: str        # as Steam has it, e.g. '"lutris"'


def parse_binary_vdf(data):
    """Steam's binary VDF, e.g. shortcuts.vdf, as nested dicts: texts as
    str, whole numbers of 32 bits as int (unsigned), others as bytes.
    ValueError if it is damaged, cut off or nested too deeply."""
    at = 0

    def text():
        nonlocal at
        end = data.find(b"\0", at)
        if end < 0:
            raise ValueError("a text without an end")
        found, at = data[at:end].decode("utf-8", "replace"), end + 1
        return found

    def entries(depth):
        nonlocal at
        if depth > MAX_SHORTCUT_DEPTH:
            raise ValueError("nested too deeply")
        found = {}
        while True:
            if at >= len(data):
                raise ValueError("cut off")
            kind = data[at]
            at += 1
            if kind == 8:                       # the end of these entries
                return found
            key = text()
            if kind == 0:
                found[key] = entries(depth + 1)
            elif kind == 1:
                found[key] = text()
            elif kind in _BINARY_SIZES:
                raw = data[at:at + _BINARY_SIZES[kind]]
                if len(raw) < _BINARY_SIZES[kind]:
                    raise ValueError("cut off")
                at += len(raw)
                found[key] = struct.unpack("<I", raw)[0] if kind == 2 else raw
            else:
                raise ValueError(f"unknown type {kind}")
    return entries(0)


def steam_shortcuts():
    """The games not from Steam that were added there (Shortcut), of all
    users of all Steam installations, sorted by name. A file that can't be
    read is left out."""
    found = {}
    for root in steam_roots():
        for path in sorted(root.glob("userdata/*/config/shortcuts.vdf")):
            try:
                with open(path, "rb") as f:
                    data = f.read(MAX_SHORTCUTS + 1)
                if len(data) > MAX_SHORTCUTS:
                    raise ValueError("too large")
                shortcuts = parse_binary_vdf(data).get("shortcuts")
            except (OSError, ValueError) as e:
                log.warning("Non-Steam games not read from %s: %s", path, e)
                continue
            if not isinstance(shortcuts, dict):
                continue
            for entry in shortcuts.values():
                if not isinstance(entry, dict):
                    continue
                # Steam has written these names in upper and lower case
                entry = {k.lower(): v for k, v in entry.items()}
                appid, name = entry.get("appid"), entry.get("appname")
                exe = entry.get("exe")
                if valid_shortcut(appid) and isinstance(name, str) and name.strip():
                    found.setdefault(appid, Shortcut(
                        appid, name, exe if isinstance(exe, str) else ""))
    return sorted(found.values(), key=lambda s: (s.name.lower(), s.appid))


def start_uri(game):
    """The address Steam starts game with (as in games.json), None if it
    isn't known: of a Steam game by its id, of another one by the entry it
    has in Steam ("shortcut"), whose long number Steam makes of its id."""
    kind, _sep, appid = game["game"].partition(":")
    if kind == "steam":
        number = appid if appid.isascii() and appid.isdigit() else None
    else:
        shortcut = game.get("shortcut")
        number = shortcut << 32 | 0x02000000 if valid_shortcut(shortcut) else None
    return None if number is None else f"steam://rungameid/{number}"


def image_size(path):
    """(width, height) of a JPEG or PNG file, read from its header."""
    try:
        with open(path, "rb") as f:
            data = f.read(65536)
    except OSError:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return width, height
        i += 2 + length
    return None


def _best_image(paths):
    """Prefer a portrait image (the library cover), else any image."""
    sized = [(p, image_size(p)) for p in paths]
    portrait = [p for p, size in sized if size and size[1] > size[0]]
    if portrait:
        return portrait[0]
    landscape = [p for p, size in sized if size]
    return landscape[0] if landscape else None


def find_cover(appid, cache_dir=None):
    """Local cover image of a Steam game, or None.

    Looks in our own download cache and in Steam's library cache, which
    newer Steam versions keep in one folder per game with hashed file
    names and older ones as "<appid>_library_600x900.jpg".
    """
    if cache_dir is not None:
        own = pathlib.Path(cache_dir) / f"steam_{appid}.jpg"
        if own.is_file():
            return own
    for root in steam_roots():
        cache = root / "appcache" / "librarycache"
        named = [cache / f"{appid}_library_600x900.jpg"]
        folder = cache / str(appid)
        if folder.is_dir():
            named.append(folder / "library_600x900.jpg")
            for p in sorted(folder.rglob("*")):
                if p.suffix.lower() in (".jpg", ".jpeg", ".png") and p not in named:
                    named.append(p)
        named.append(cache / f"{appid}_header.jpg")
        best = _best_image([p for p in named if p.is_file()])
        if best:
            return best
    return None


def download_cover(appid, cache_dir, timeout=10):
    """Fetch the cover from Steam's servers into cache_dir; returns the path.

    Only called when the user turned on cover downloads. Tries each file on
    each server in turn; a try that fails just leads to the next one.

    timeout: seconds for connecting and for each read. Each try reads up
    to MAX_COVER bytes (a larger announced size is refused before reading)
    and until COVER_DEADLINE seconds after it started, checked around each
    read of the body: best effort, no total limit. Looking up the name,
    connecting, TLS and the headers are bound only by the timeout of each
    step, one read that blocks can end up to the timeout after the
    deadline, and the four tries can take about four deadlines in all.
    Redirects are followed to https:// only (fetch.open_https); a try
    redirected elsewhere fails like any other.
    """
    dest = pathlib.Path(cache_dir) / f"steam_{appid}.jpg"
    for file in ("library_600x900.jpg", "header.jpg"):
        for url in CDN_URLS:
            start = time.monotonic()
            try:
                req = urllib.request.Request(url.format(appid=appid, file=file),
                                             headers={"User-Agent": USER_AGENT})
                with fetch.open_https(req, timeout) as resp:
                    if resp.status != 200 or not resp.headers.get(
                            "Content-Type", "").startswith("image/"):
                        continue
                    # also tells a cover cut short: fewer bytes than announced
                    data = fetch.read_body(resp, MAX_COVER,
                                           start + COVER_DEADLINE)
            # HTTPException: e.g. a broken status line or an answer cut short;
            # fetch.Error: too big, too slow, or fewer bytes than announced
            except (OSError, ValueError, http.client.HTTPException,
                    fetch.Error) as e:
                if isinstance(e, urllib.error.HTTPError):
                    release(e)              # it holds the answer, unread
                log.debug("Cover %s for app %s: %s", file, appid, e)
                continue
            try:
                safe_files.write_file(dest, data)
            except OSError as e:
                log.warning("Could not save cover of app %s: %s", appid, e)
                return None
            return dest
    return None


# ---------------------------------------------------------------------------
# Running games
# ---------------------------------------------------------------------------
def program_key(name):
    """Normalised program name: "AC2-Win64-Shipping.exe" -> "ac2-win64-shipping".

    Only ".exe" is dropped: Windows games show up with or without it,
    depending on how Wine or Proton started them. Other endings such as
    ".x86_64" or ".sh" belong to the name.
    """
    name = re.split(r"[\\/]", name.strip())[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


# Programs that run another file given as their first argument.
INTERPRETERS = re.compile(r"^(sh|bash|dash|zsh|python[\d.]*|perl|java|mono|"
                          r"wine(64)?(-preloader)?|wine64-preloader)$")
COMM_LENGTH = 15        # Linux cuts process names (comm) to this length


def _program_names(pid_dir):
    """Names a process can be recognised by, best name first.

    - .exe files on the command line: Windows games under Wine/Proton
    - the file it was started as, or the script an interpreter runs
    - the executed file (/proc/<pid>/exe), e.g. behind a wrapper
    - the process name, which Linux cuts to 15 characters
    """
    names = []
    try:
        argv = [a.decode(errors="replace")
                for a in (pid_dir / "cmdline").read_bytes().split(b"\0") if a]
    except OSError:
        argv = []
    names += [a for a in argv if a.lower().endswith(".exe")]
    if argv:
        names.append(argv[0])
        if len(argv) > 1 and INTERPRETERS.match(program_key(argv[0])) \
                and not argv[1].startswith("-"):
            names.append(argv[1])
    try:
        names.append(str(pathlib.Path(pid_dir / "exe").readlink()))
    except (OSError, AttributeError):
        pass
    try:
        names.append((pid_dir / "comm").read_text())
    except OSError:
        pass
    return [n for n in names if program_key(n)]


def _steam_app(pid_dir):
    try:
        environ = (pid_dir / "environ").read_bytes()
    except OSError:
        return None                         # another user's process
    for entry in environ.split(b"\0"):
        if entry.startswith((b"SteamAppId=", b"SteamGameId=")):
            appid = entry.split(b"=", 1)[1].decode(errors="replace")
            if appid.isdigit() and appid != "0":
                return appid
    return ""


def running_games(proc=None):
    """Ids of running games: "steam:<appid>" and "process:<program name>".

    Steam sets SteamAppId (or SteamGameId) for every game it starts, native
    or through Proton. Other games are recognised by their program name,
    see _program_names(). Only processes of the current user can be read,
    which is all we need.
    """
    found = set()
    for pid_dir in (proc or PROC).iterdir():
        if not pid_dir.name.isdigit():
            continue
        appid = _steam_app(pid_dir)
        if appid is None:
            continue
        if appid:
            found.add(steam_id(appid))
        for name in _program_names(pid_dir):
            found.add("process:" + program_key(name))
    return found


def steam_launches(proc=None):
    """{"steam:<appid>": {(pid, start time), ...}}: the process Steam starts
    a game under ("reaper SteamLaunch AppId=<appid> -- ..."). It lasts until
    the game has ended, also while a launcher restarts the game itself."""
    found = {}
    for pid_dir in (proc or PROC).iterdir():
        if not pid_dir.name.isdigit():
            continue
        try:
            argv = (pid_dir / "cmdline").read_bytes().split(b"\0", 3)
        except OSError:
            continue
        if (len(argv) < 3 or argv[0].rsplit(b"/", 1)[-1] != b"reaper"
                or argv[1] != b"SteamLaunch" or not argv[2].startswith(b"AppId=")):
            continue
        appid = argv[2][len(b"AppId="):].decode(errors="replace")
        start = _start_time(pid_dir)
        if appid.isdigit() and start:       # 0: just ended
            found.setdefault(steam_id(appid), set()).add((pid_dir.name, start))
    return found


def is_running(game_id, running):
    """Whether the game with this id is among running_games()."""
    if game_id in running:
        return True
    # A long program name may only be known by its cut process name.
    kind, _sep, key = game_id.partition(":")
    return kind == "process" and len(key) > COMM_LENGTH and \
        f"process:{key[:COMM_LENGTH]}" in running


def _start_time(pid_dir):
    try:
        stat = (pid_dir / "stat").read_text()
        return int(stat.rsplit(")", 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return 0


def running_programs(proc=None):
    """[(name, command line)] of the user's running programs, newest first.

    For choosing a game that isn't started by Steam while it runs.
    """
    procs = []
    own = str(os.getpid())
    for pid_dir in (proc or PROC).iterdir():
        if not pid_dir.name.isdigit() or pid_dir.name == own:
            continue
        if _steam_app(pid_dir) is None:
            continue
        names = _program_names(pid_dir)
        if not names:
            continue
        try:
            cmdline = (pid_dir / "cmdline").read_bytes().replace(
                b"\0", b" ").decode(errors="replace").strip()
        except OSError:
            cmdline = ""
        if not cmdline:                     # kernel threads
            continue
        name = re.split(r"[\\/]", names[0].strip())[-1]
        procs.append((_start_time(pid_dir), name, cmdline))
    seen, result = set(), []
    for _t, name, cmdline in sorted(procs, key=lambda p: -p[0]):
        if program_key(name) not in seen:
            seen.add(program_key(name))
            result.append((name, cmdline))
    return result


class StartWatch:
    """Tells which games started or stopped, from repeated running checks.

    A game counts as started once, when it shows up; while it runs, nothing
    is reported again, so changes the user makes are kept. It counts as
    stopped only after it was gone for GONE_SECONDS, so a launcher that
    restarts the game process doesn't look like a second start. A game Steam
    started anew counts as started at once, however short it was gone.
    The application keeps one StartWatch, so rebuilding the window (e.g.
    after changing the language) doesn't forget which games already run.
    """

    def __init__(self, gone_seconds=None, clock=time.monotonic):
        self.gone_seconds = GONE_SECONDS if gone_seconds is None else gone_seconds
        self.clock = clock
        self.running = set()        # started and not yet stopped
        self._missing = {}          # id -> when it was first seen gone
        self._launches = {}         # id -> its launches by Steam last seen

    def update(self, active, launches=None):
        """Ids of the games running now -> (started, stopped). launches:
        those of them started by Steam, see steam_launches()."""
        now = self.clock()
        active = set(active)
        for game_id in active:
            self._missing.pop(game_id, None)
        started = active - self.running
        for game_id, seen in (launches or {}).items():
            if game_id not in active or not seen:
                continue
            if seen.isdisjoint(self._launches.get(game_id, seen)):
                started.add(game_id)
            self._launches[game_id] = set(seen)
        for game_id in self.running - active:
            self._missing.setdefault(game_id, now)
        stopped = {g for g, since in self._missing.items()
                   if now - since >= self.gone_seconds}
        for game_id in stopped:
            del self._missing[game_id]
            self._launches.pop(game_id, None)
        self.running = (self.running | active) - stopped
        return started, stopped

    def replace(self, old, new, active):
        """A game is recognised as new instead of old from now on. If new
        runs already (active), it doesn't count as started."""
        self.forget(old)
        if active:
            self.running.add(new)

    def forget(self, game_id):
        """The user starts this game anew: it counts as started once it
        runs, however short it was gone."""
        self.running.discard(game_id)
        self._missing.pop(game_id, None)
        self._launches.pop(game_id, None)

    def shown(self):
        """Ids of the games to show as running: gone earlier than they count
        as stopped, but not at the first look that doesn't find them."""
        now = self.clock()
        return {g for g in self.running
                if now - self._missing.get(g, now) < SHOWN_SECONDS}
