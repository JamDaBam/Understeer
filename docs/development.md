# Development

How to translate, run, test, release and build Understeer.

- [Translations](#translations)
- [Running from a checkout](#running-from-a-checkout)
- [Tests and screenshots](#tests-and-screenshots)
- [Releasing](#releasing)
- [Build tools](#build-tools)

## Translations

Understeer uses your system language when a translation is available and falls back to English otherwise. You can also pick a language under *Preferences → General*. Translations are plain gettext `.po` files in [`locale/`](../locale/), so tools like Poedit or Weblate can edit them. `locale/en.po` keeps the English text unchanged; it makes sure English is used when it comes first in your language list (for example `LANGUAGE=en_US:de`).

To add a language:

1. Copy `locale/understeer.pot` to `locale/<code>.po`, for example `locale/fr.po`.
2. Fill in every `msgstr`. Keep placeholders such as `{name}` or `{n}` unchanged.
3. Add the language's own name to `LANGUAGE_NAMES` in [`understeer/i18n.py`](../understeer/i18n.py), for example `"fr": "Français"`, so it shows up in the language menu.
4. Test it with `LANGUAGE=fr python3 -m understeer`.

After changing text in the code, run `python3 tools/update_translations.py`. It updates the template and adds new strings to every `.po` file while keeping existing translations.

## Running from a checkout

Run the app from a checkout with `python3 -m understeer` (needs PyGObject with GTK 4 and Libadwaita 1.5 or newer). The code lives in the `understeer/` package:

| Module | Contents |
|---|---|
| `settings.py` | The settings shown in the app (sysfs attribute, range, tab, description) |
| `device.py` | Finding the wheelbase, reading and writing sysfs, the mode of the tuning menu, permission hints and joining the `games` group |
| `answers.py` | Whether the wheelbase took a value: the events its reports cause in the kernel |
| `apply_result.py` | What became of applying a preset: written, read back, not taken or failed |
| `display.py` | Which text the steering wheel display can show, and writing or clearing it |
| `leds.py` | The LEDs of the steering wheel, for the diagnostics |
| `sysfs.py` | Writing to a file of the driver, for the display and the LEDs |
| `capabilities.py` | Which hardware functions the wheelbase, wheel and pedals offer (`python3 -m understeer.capabilities` shows them) |
| `device_info.py` | What can be told about the connected wheelbase and driver, for *Device Details* and GitHub issues |
| `inputs.py` | Live steering angle and pedal travel from `/dev/input/event*` |
| `axis_health.py` | The health check of the steering and the pedals |
| `config.py` | Presets and app settings in `~/.config/Understeer/` |
| `safe_files.py` | Reading and writing files so that nothing is lost, used by every module that saves something |
| `preset_search.py` | Searching the saved presets |
| `sharing.py` | Sharing presets as a file or text, and finding presets in pasted text |
| `library.py` | The catalog format of the Community Library and how it is checked ([data contract](preset-library.md)) |
| `community.py` | Downloading the catalog and keeping the last good one |
| `library_search.py` | Searching and filtering the catalog |
| `compatibility.py` | Whether a community preset was made on the same wheelbase model |
| `submission.py` | Preparing a preset as a submission to the Community Library |
| `github_form.py` | The address of the submission form on GitHub, filled in |
| `trash.py` | The trash for deleted presets and games |
| `names.py` | Long names cut short for menus and messages |
| `games.py` | Installed Steam games, their covers, which games are running and how Steam starts them |
| `steamgriddb.py` | Searching covers on SteamGridDB |
| `fetch.py` | Getting one small file from a fixed address: the catalog and the list of releases |
| `log.py` | Session log file |
| `themes.py` | Themes, accent colours and corner radius as a stylesheet |
| `report.py` | Problem reports: a filled-in GitHub issue |
| `backup.py` | Export and import of presets, games and settings |
| `background.py` | Starting at login, in the background |
| `releases.py` | The release notes in the metainfo file, for *What's New* and GitHub |
| `updates.py` | Looking for a new version and updating the AppImage |
| `i18n.py` | Loading translations from `locale/` |
| `ui/window.py` | The main window: device sync, writing, slots, games watch |
| `ui/live_input.py`, `ui/presets.py`, `ui/preferences.py` | Parts of the main window: live input, presets, preferences with export and import |
| `ui/` (others) | Games page, cover search, setting tiles and other widgets |
| `app.py` | Application start |

Everything outside `ui/`, `inputs.py` and `app.py` works without GTK.

## Tests and screenshots

Run the tests with `python3 -m pytest` (needs pytest, for example `sudo apt install python3-pytest`). They use a fake sysfs and temporary folders, so no wheelbase or password is needed. One test runs the whole app on an invisible screen; it needs Xvfb (`sudo apt install xvfb`) and is skipped without it.
GitHub runs them on every push and pull request, and a release is only built when they pass.

The test of the whole app ends itself after 200 seconds, so a hang doesn't block the run (`tests/ui_smoke.py`; `tests/test_ui.py` stops its process after 210). It usually takes about 140 seconds. Until 2.5.0 the limit was 170 seconds, which left little room on a slow machine. If the test gets close to the limit, look for what became slower before raising it again: on the way to closable preset folders it was the app itself, which kept old tiles in memory.

The screenshots in `docs/` are made the same way: `python3 tools/screenshots.py` runs Understeer with a fake wheelbase and example presets and games in a home folder of its own and saves them, in a 1040 px window and one in a maximized Full HD window. Your configuration isn't touched; only the covers of the example games are copied from your Steam cache, if it has them.

## Releasing

To release a version, first add it with its changes (in English and German, see the comment there) to `<releases>` in `io.github.JamDaBam.Understeer.metainfo.xml`, then push a tag like `v1.9.0` on a commit that is already on `main`; the release build refuses a tag on any commit not in the history of `main`. The app opens these notes as *What's New* after an update (also in the main menu), and the release build takes the GitHub release notes from there; without them it stops. A paragraph without a full stop, colon, question or exclamation mark at its end, such as *Bug Fixes*, becomes a heading on GitHub.

## Build tools

`build.sh` packs the AppImage with [appimagetool](https://github.com/AppImage/appimagetool) and the [type 2 runtime](https://github.com/AppImage/type2-runtime), both from their `continuous` releases. Those addresses are moving upstream references, so `build.sh` pins the exact files by their SHA-256 (`TOOL_SHA256`, `RUNTIME_SHA256`). It downloads a tool only when the file is missing, into a temporary file that takes the tool's name only once its checksum matches, checks both tools again right before appimagetool runs and hands it the runtime with `--runtime-file`, so it downloads none of its own. A file with another checksum stops the build: a changed download is left under a `.download.*` name and never used, and a wrong file already there is neither used nor replaced (move it away to download it again).

So a new upstream build makes the build fail on purpose. To take it, review the new file, put its SHA-256 into `build.sh`, run the tests and build and check an AppImage before releasing with it. The checksum only shows that the file is the one that was reviewed, not who made it; it doesn't keep upstream from removing the file, and the builds are not bit-for-bit reproducible.

The GitHub Actions the workflows use are pinned to full commit SHAs, with their version in a comment. To update one, check on the official repository which commit the new release tag points to, then change the SHA and the comment together.
