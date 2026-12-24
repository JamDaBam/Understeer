# User guide

What Understeer can do, in detail. For a short overview and the installation see the [README](../README.md).

- [Tuning](#tuning)
- [Wheelbase and steering wheel](#wheelbase-and-steering-wheel)
- [Presets](#presets)
- [Community Preset Library](#community-preset-library)
- [Games and background](#games-and-background)
- [Diagnostics](#diagnostics)
- [Look, language and data](#look-language-and-data)
- [Reporting problems](#reporting-problems)

## Tuning

### Live tuning

Changes reach the wheelbase while you move a control, so you feel them immediately. Undo single settings or everything since loading. Switching the slot or changing a value on the wheelbase shows up in the app right away.

### Everything on one view

*Tuning* shows the live steering angle and pedals on top and all settings below in three tabs: steering & force feedback, wheel feel, pedals & paddles. Rarely changed signal settings are folded away. *Presets*, *Games* and *Diagnostics* are one click away in the header bar; everything else is in the *Preferences* (main menu or Ctrl+,).

### Live input display

See the current steering angle and how far each pedal is pressed, including the maximum reached. Useful to find the brake force you need for 100 %.

### Wheel & force feedback

Steering angle with quick select, force feedback strength, force/spring/damper effects, scaling, intensity and interpolation.

### Wheel feel

Natural damper, friction and inertia, wheel vibration and drift mode.

### Pedals

Load cell brake force, brake level LED and FullForce, plus a rumble test for ClubSport V3 / CSL Elite pedals.

### Large windows

In a maximized window, e.g. on a Full HD or 4K screen, the pages use the width: the settings get wider tiles with longer sliders, and the Presets and Games pages show more tiles per row.

![Tuning in a maximized Full HD window with wider tiles](wide.png)

## Wheelbase and steering wheel

### Plug and play

Switch the wheelbase on or plug it in while Understeer is open, it is found by itself.

### Your hardware

*Preferences → Wheelbase* shows your wheelbase, the steering wheel on it and their firmware versions (the wheelbase firmware needs hid-fanatecff 0.2.3, the steering wheel and its firmware its current `master`, see [Prerequisites](driver-and-permissions.md#which-driver-you-need)). Changing the steering wheel shows up right away. *Device Details* there show the device name, USB vendor and product ID and the kernel driver (version and build); where something is missing it says whether the installed driver doesn't offer it, it isn't available right now (e.g. no steering wheel on the wheelbase) or it is unknown (e.g. a wheel Understeer has no name for). Firmware versions are only shown as the driver reports them. The copy button next to *Hardware* copies all of it as a table for a GitHub issue, without serial numbers, USB ports or anything about you.

![Hardware information in the preferences: wheelbase, steering wheel, firmware and device details. Example data of a simulated wheelbase, not measured on real hardware](hardware.png)

### Standard or Advanced tuning menu

*Preferences → Wheelbase* shows which tuning menu the wheelbase has on its display and switches it: Advanced has all settings and the tuning slots, Standard a short menu without them. Understeer changes the settings in both, so this is only needed to use the tuning slots. In Standard mode the slot menu offers the two setups of that menu, *Auto* and *Custom* (e.g. A SET and C SET), which can be named under *Slot Names in the Standard Menu*; *Slot Names* names Auto and slots 1–5 of the Advanced menu. Understeer remembers the slot last used in each mode and goes back to it after switching, also when the menu is switched on the wheelbase; in Advanced mode the slot menu shows *Auto* while the wheelbase is on that setup. Switching the menu on the wheelbase is followed right away. Shown when the driver offers it (hid-fanatecff 0.1.1 or newer); from Understeer 2.4.0, switching needs the tuning interface of hid-fanatecff 0.3.0 or newer (see [Prerequisites](driver-and-permissions.md#which-driver-you-need)).

### Steering wheel display test

Not every steering wheel has an LED display, and the driver can't tell. *Preferences → Wheelbase* shows a short text on it (`888` lights every segment) and clears it, so you can see whether yours has one and Understeer can write to it. Nothing is written until you click *Show* or *Clear*, and the text stays when Understeer closes; a game that uses the display replaces it. Shown are digits, letters except K, M, V, W and X, `- _ [ ]`, and a point or comma after a character lights its point. Needs write access to the `display` file of hid-fanatecff (its udev rule allows it for its group, usually `games`).

### Preset name on the wheel display

Optional, off by default (*Preferences → Wheelbase → Show Preset Name on Wheel Display*). When you apply a preset yourself, in the window or from the tray menu, and its application is confirmed, the steering wheel display shows the first three characters of its name that it can show: accents are dropped, spaces and characters it can't show (K, M, V, W, X, ...) are left out, e.g. *Rally 1* → `Ral`, *F1 2024* → `F12`. A name with nothing it can show clears the display instead. No preset name is sent while a preset waits for *Apply*; once you click *Apply* and the application is confirmed, its name is shown too. When a game's preset is applied automatically, Understeer leaves the display unchanged. It does the same when you switch slots, also when returning to a slot whose preset is active again (switching in its own menu, the wheelbase uses the display itself and may cover the name). Nothing is written for an unconfirmed application or when the same text is what Understeer wrote last. A game that uses the display replaces the name; as Understeer can't see that, applying the same preset again may not bring the name back.

## Presets

### Tuning slots & presets

Switch between the 5 tuning slots of the wheelbase, name them like on its display, and keep named presets for your games. Apply a preset with one click (its values are then what Undo goes back to), save your changes back into it, rename it with the pencil next to its name, and look at its values first in its ⋮ menu (what differs from your current settings is marked); before a preset is overwritten, Understeer lists every setting that changes in it (e.g. 70 % → 85 %). Quitting or applying a preset with unsaved changes to the active preset asks whether to save them first. Balanced sim racing defaults are built in. A preset chosen while the wheelbase is off isn't written by itself once you switch it on: apply it then with the button in the message or with *Apply “…”* in the *Presets* menu. After the wheelbase was off, the preset applied before is marked with *?* until its values have been read again; if one differs, the mark stays. A preset belongs to the slot it was applied in: after switching slots, here or on the wheelbase, the preset last applied in the new slot is active again (or none), so another slot's values are never offered for saving into it. *Remove “…” from Slot* in the *Presets* menu takes the active preset out of the slot again: its values stay on the wheelbase and the preset stays as it is.

![Presets page with presets without a folder and in a folder](presets.png)

![Values of a preset before applying it, with the settings that differ from the current ones marked](preset-values.png)

### Folders for presets

Several presets for one game, e.g. for drifting, crawling and rally in BeamNG.drive? Make a folder with *New Folder…* on the *Presets* page and drag presets onto it, or drop a preset on *New Folder…* to make one with it. While you drag, the page scrolls near its top and bottom edge. The *Presets* menu and the tray menu show each folder as a submenu.

### Finding presets

Type into the search on the *Presets* page to see only the presets whose name or folder matches. The search and the buttons next to the heading stay in place while the presets scroll.

### Share presets

Found the perfect setup? Share it with others. *Share* in the ⋮ menu of a preset saves it as a file or copies it as readable text, ready for Discord or a forum post, or as plain JSON. Got presets from someone else? *Paste Text…* on the *Presets* page takes anything you copied, even a whole forum thread: Understeer finds every preset in it, shows their values and lets you pick which ones to add. If you already have one with the same name, you see what differs and choose to replace it or keep both. Only known settings within their ranges are taken, so pasted text can't do anything else. *Import File…* does the same with files.

### Deleting and the trash

*Select* on the *Presets* and *Games* page lets you pick several tiles and delete them at once; one is deleted from its ⋮ menu. Nothing is gone right away: the message offers *Undo*, and deleted presets and games stay in the trash for 30 days. *Trash* next to *Select* opens it, on each page for its own kind; there you can restore them or delete them for good. A game comes back with its preset and picture; a game that uses a deleted preset gets it back once the preset is restored.

![Choosing presets to delete them at once](select.png)

## Community Preset Library

The Community Library is the most important new feature of Understeer 2.4.0: presets that others shared, built into the app. It is still experimental, and I want to develop it further based on the experience and feedback of the community.

![Community Library with search, filters and how each preset's wheelbase compares, shown with made-up example entries](library.png)

### Browsing

*Community Library…* on the *Presets* page loads the catalog from [Understeer-Presets](https://github.com/JamDaBam/Understeer-Presets), which needs no account. Search the presets, filter them by game, wheelbase and tag, or tick *Only my wheelbase*. Without a connection the catalog loaded last is shown. Entries marked *Example* only show what the library looks like and are not recommended setups.

### Importing

A preset's page shows its author, game, wheelbase, values and whether it was made on the same model as yours. *Import Preset* adds it to your presets after you confirm, with only the settings Understeer knows, within their ranges. Nothing is written to the wheelbase until you apply the preset yourself. For another or an unknown wheelbase model you first confirm that you checked the values. A matching model doesn't mean that every value suits your wheelbase: variants of a model can differ, the values aren't checked against it, and the attached steering wheel is currently not taken into account.

### Sharing

*Share → Share with Community…* in the ⋮ menu of a saved preset asks for its name, game, wheelbase, author name and a description (tags are optional), checks them and shows the entry for review. *Continue on GitHub…* then opens the [submission form](https://github.com/JamDaBam/Understeer-Presets/issues/new?template=community-preset.yml) in your browser with the entry filled in. The entry travels in the address of that page, so GitHub receives it as soon as the page opens; Understeer itself sends nothing else. No issue and no catalog entry is made until you submit the form yourself (needs a GitHub account), and a submission is checked before it appears in the catalog. Shared presets are public under CC0.

Bug reports, ideas and suggestions for improvement are welcome in the [issue tracker](https://github.com/JamDaBam/Understeer/issues); a discussion or poll in the community may follow.

## Games and background

### Presets per game

Give each game a preset on the *Games* page. While Understeer runs, it applies the preset once when the game starts. For that, the wheelbase has to be connected and its settings have to be changeable at that moment; a connected wheelbase alone is no guarantee (e.g. the setup *Auto* is read-only). A game already running when Understeer itself starts counts as starting then. Later, while the game is running, Understeer doesn't apply the preset by itself, neither when you switch on, plug in or reconnect the wheelbase nor when its settings become changeable again: apply the preset yourself then, e.g. from the *Presets* menu. Steam games (native, Flatpak or Snap Steam, all libraries) are found automatically and shown with their cover. Other games (Lutris, Heroic, Wine, native) are recognised by their program: pick it from the running programs or choose its file. Covers come from Steam's local cache; downloading missing ones is optional and off by default. Any game can get its own picture, also chosen from [SteamGridDB](https://www.steamgriddb.com) with your free personal API key.

![Games page with a preset for each game and BeamNG.drive running](games.png)

### In the background

Under *Preferences → General*, Understeer can keep running when you close its window, with an icon in the system tray (KDE Plasma, Cinnamon, XFCE and others; GNOME with the AppIndicator extension), and start at login. Then the presets of your games are applied without opening it first, and a notification tells you whether that worked (can be switched off under *Preferences → Games*). Click the icon to open it. Its menu applies one of your presets without opening the window and quits Understeer, as does *Quit* in the main menu (Ctrl+Q).

## Diagnostics

A view of its own for checking your hardware without starting a game, in three tabs. Nothing here changes a setting.

- *Axes* shows every axis of the wheel and the pedals with its raw and normalized value, the range the device reports, the range seen since the last reset, and flat, fuzz and resolution. Its **health check** covers the steering and the axes you gave a role on the *Pedals & Paddles* tab: a tile turns green once the axis was moved through its whole range, and orange for a possible fault – a pedal that never reaches full travel, doesn't come back to 0 % or jitters at rest (often a dirty potentiometer or a drifting load cell), or a wheel that moves while it should be let go. *Measure Rest Values* takes three seconds with hands and feet off. *Report a Problem* adds the results, so a report shows whether the hardware measures cleanly.
- *Buttons* shows every button as a numbered cell, lit while held and green once pressed, with its name, code and the number games see (SDL).
- *LEDs* switches the rev and flag LEDs one by one, shows the colours of RGB LEDs and runs a short test that can be stopped at any time. LEDs your hardware doesn't have aren't shown; when you leave the tab, the LEDs are set back as they were. Needs write access to the LED files of hid-fanatecff (its udev rule allows it for its group, usually `games`).

![Health check on the Axes tab of Diagnostics: steering and throttle ready, the brake doesn't reach full travel](diagnostics.png)

## Look, language and data

### Your look

Every setting is a tile with its value in large type, in two sizes (*Full* or *Compact*). Under *Preferences → General* you choose light, dark or system colours, one of four themes (Standard, Carbon, Midnight, Pit Lane), an accent colour and the corner radius (3 px by default).

### Translations

Available in English and German, chosen automatically or under *Preferences → General*. More languages can be added easily (see [Translations](development.md#translations)).

### Moving to another computer

*Preferences → Data* exports presets, games with their pictures and your settings into one ZIP file and imports them on the other computer. Your SteamGridDB API key is left out: enter it again there. Exports made with Understeer 2.4.0 or older can still contain it, so don't share those.

## Reporting problems

The easiest way: choose **Report a Problem…** in the main menu (also under *Preferences → Data*, *About Understeer → Report an Issue* and on every error message). Write what happened, then click **Open on GitHub**. Understeer opens a [new issue](https://github.com/JamDaBam/Understeer/issues/new?template=bug_report.yml) with the versions, your wheelbase and steering wheel (USB IDs, firmware, driver build), its access rights and the end of the log already filled in. Your user name and home folder are left out, and nothing is sent until you submit the issue on GitHub (you need a GitHub account). The report is also put on the clipboard. Ideas are welcome too: on GitHub, choose *Suggest an idea* under [New issue](https://github.com/JamDaBam/Understeer/issues/new/choose).

Understeer writes a log file for every session to `~/.local/state/Understeer/understeer.log`; the one of the previous start is kept as `understeer.previous.log`. It records the wheelbase, the driver version, the access rights of the tuning settings and every value written, including the reason when the driver rejects one. If you are asked for the whole file, open its folder under *Preferences → Data → Log File* and drag it into the issue.
