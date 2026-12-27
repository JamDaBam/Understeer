# User guide

How to use Understeer, step by step and in detail. For a short overview and the installation see the [README](../README.md).

- [Finding your way around](#finding-your-way-around)
- [Tuning](#tuning)
- [Tuning slots and the tuning menu](#tuning-slots-and-the-tuning-menu)
- [Presets](#presets)
- [Sharing presets](#sharing-presets)
- [Community Library](#community-library)
- [Games](#games)
- [Running in the background](#running-in-the-background)
- [Your hardware](#your-hardware)
- [Steering wheel display](#steering-wheel-display)
- [Diagnostics](#diagnostics)
- [Appearance and language](#appearance-and-language)
- [Moving to another computer](#moving-to-another-computer)
- [Reporting problems](#reporting-problems)

## Finding your way around

The header bar switches between four views:

| View | What it is for |
|---|---|
| *Tuning* | Changing the settings of the wheelbase |
| *Presets* | Saving, applying and sharing complete setups |
| *Games* | Giving each game its preset, starting games |
| *Diagnostics* | Checking wheel, pedals, buttons and LEDs |

The header bar also has the tuning slot, the *Presets* menu and a button to undo your changes. Everything else is in the *Preferences* (main menu or Ctrl+,).

You can switch the wheelbase on or plug it in while Understeer is open: it is found by itself.

In a maximized window, the pages use the whole width, with wider tiles and more of them per row.

![Tuning in a maximized Full HD window with wider tiles](wide.png)

## Tuning

Changes reach the wheelbase as soon as you let go of a control. Changes made on the wheelbase itself show up in the app right away.

You can undo a single setting on its tile, or everything since the values were loaded or a preset was applied with the undo button in the header bar.

Some wheelbases take only certain values of a setting. A CSL DD, for example, may know only 0 % and 100 % for the wheel vibration. If yours doesn't take a value, the control goes back, and the tile tells which value was not taken. A preset with such a value is applied *with limits*, and keeps the value when you save it, unless you change that setting yourself.

The settings are in three tabs:

| Tab | Settings |
|---|---|
| *Steering & Force Feedback* | Steering angle with quick select; force feedback strength; force, spring and damper effects |
| *Wheel Feel* | Natural damper, friction and inertia; wheel vibration; drift mode |
| *Pedals & Paddles* | Brake force and brake level LED for load cell brakes; FullForce; mode of the analogue paddles |

Force feedback scaling, force effect intensity and the interpolation filter are rarely changed, so they are folded away under *Signal* in the first tab.

### Steering angle and pedals

The top of the page shows the current steering angle and how far each pedal is pressed, including the maximum reached. This helps you find the brake force you need for 100 %.

Under *Pedal Axes* on the *Pedals & Paddles* tab, you tell Understeer which axis is which: press a pedal, see which bar moves and choose what it is from the list below it.

Some hardware also reports axes nothing is connected to. Click the eye button of such an axis to hide it. It then disappears from this tab, the top of the page and the *Axes* tab of the diagnostics, and the health check leaves it out. To get it back, turn on *Show hidden axes* and click its eye button again. It keeps what you had chosen for it.

## Tuning slots and the tuning menu

The wheelbase keeps its settings in 5 tuning slots. Choose one in the header bar, or on the wheelbase itself: Understeer follows right away.

You can name the slots like on the display of your wheelbase, under *Preferences → Wheelbase → Slot Names*.

### Standard or Advanced

The wheelbase has two tuning menus on its display:

| Menu | What it offers |
|---|---|
| Advanced | All settings, the setup *Auto* and slots 1–5 |
| Standard | A short menu with two setups, *Auto* and *Custom* (e.g. A SET and C SET) |

Understeer changes the settings in both. You only need the Advanced menu to use the tuning slots. Switch it with *Preferences → Wheelbase → Advanced Tuning Menu*.

- Understeer remembers the slot last used in each menu and goes back to it after switching, also when you switch on the wheelbase.
- The setups of the Standard menu have names of their own, under *Slot Names in the Standard Menu*.
- The setup *Auto* is read-only. In the Advanced menu, the slot list shows it only while the wheelbase is on it, so you can't switch to it from there. You can name it under *Slot Names* too.

The switch is only shown if the driver offers it (hid-fanatecff 0.1.1 or newer). From Understeer 2.4.0, using it needs the tuning interface of hid-fanatecff 0.3.0 or newer, see [which driver you need](driver-and-permissions.md#which-driver-you-need).

## Presets

A preset holds a complete setup under a name. Balanced sim racing defaults are built in.

![Presets page with presets without a folder and in a folder](presets.png)

### Saving and applying

- **Save:** *Save as Preset…* saves all current settings under a new name.
- **Look first:** *Show Values* in the ⋮ menu of a preset lists its values and marks those that differ from your current settings.
- **Apply:** One click on *Apply*, or choose the preset in the *Presets* menu. Undo then goes back to the values of this preset. Understeer reads the values back a moment later and tells you if some of them differ.
- **Update:** *Save Here* saves your current settings into the active preset. Before a preset is overwritten, Understeer lists every setting that changes, e.g. 70 % → 85 %. You can [go back](#previous-versions) later.
- **Rename:** Click the pencil next to its name.

If the active preset has unsaved changes, Understeer asks whether to save them before you apply another one or quit.

![Values of a preset before applying it, with the settings that differ from the current ones marked](preset-values.png)

### Notes

A note keeps with a preset what its name can't tell, e.g. the car, the track or what you changed.

- **Add or change it:** Choose *Add Note…* or *Edit Note…* in the ⋮ menu of the preset. A note can have up to 500 characters. Save it empty to remove it.
- **See it:** The tile shows the first two lines, and all of it when you point at them. *Show Values* shows the whole note too.
- **It stays with the preset** when you rename it, move it to a folder, save other settings into it or replace it with an import.

> **Notes are for you.** They are left out when you share a preset, also with the community. An export of everything under *Preferences → Data* contains them.

### Comparing two presets

*Compare With…* in the ⋮ menu shows a preset next to another saved one. Choose the other one at the top. It starts with the active preset, or else with one from the same folder if there is one.

Only the settings that differ are listed. *not set* means that the preset doesn't hold this setting. Nothing is written to the wheelbase.

![Two saved presets next to each other, with only the settings that differ](preset-compare.png)

### Previous versions

When you save other settings into a preset or replace it with an import, Understeer keeps the values it had until then, up to 10 versions per preset.

1. Choose *Previous Versions…* in the ⋮ menu of the preset. The entry is there once a version has been kept.
2. Choose a version at the top, by the date and time it was replaced. Below you see the settings that differ from the preset as it is saved now. Your current settings on the *Tuning* page play no part in it.
3. Click *Restore*. The saved preset gets these values back.

![An earlier version of a preset next to the preset as it is saved now](preset-versions.png)

If it is the active preset, it is applied right away. Understeer asks about unsaved changes first. If settings can't be changed at that moment, e.g. on the read-only setup *Auto*, only the saved preset changes, and Understeer says so.

If another preset is active, nothing is applied: the active preset and the wheelbase stay as they are.

The values you replace this way are kept as a version too, so you can go back again. Name, folder and note don't belong to a version: they stay as they are.

The versions stay with the preset when you rename it, move it to a folder, or delete and restore it. Like notes, they are left out when you share a preset, and an export of everything under *Preferences → Data* contains them.

### Presets and slots

A preset belongs to the slot you applied it in. When you switch slots, here or on the wheelbase, the preset last applied in the new slot becomes active again, or none. This way you are never offered to save the values of another slot into it.

*Remove “…” from Slot* in the *Presets* menu takes the active preset out of the slot. Its values stay on the wheelbase, and the preset itself doesn't change.

### When the wheelbase was off

- **You chose a preset while it was off:** It isn't written by itself once you switch the wheelbase on. Click the button in the message, or *Apply “…”* in the *Presets* menu. While Understeer runs [in the background](#running-in-the-background), a notification offers it.
- **You applied a preset before it was off:** The preset is marked with *?* until its values have been read again. If one of them differs, the mark stays.

### Finding and sorting

- **Search:** Type into the search on the *Presets* page to see only presets whose name, folder or note matches.
- **Folders:** Useful for several presets of one game, e.g. drifting, crawling and rally in BeamNG.drive. Click *New Folder…* and drag presets onto the folder, or drop a preset on *New Folder…* to start one with it.
- **Close folders:** Click the name of a folder to close it, and again to open it. This also works for *Without Folder*, and Understeer remembers it. You can still drag presets onto a closed folder. A search always shows what it finds. *Select* only takes presets you can see, so open a folder first to pick presets in it.

The *Presets* menu and the tray menu show each folder as a submenu.

### Deleting and restoring

Delete a single preset from its ⋮ menu. To delete several at once, click *Select* and pick them. Games are deleted the same way on the *Games* page.

Nothing is gone right away. The message offers *Undo*, and deleted presets and games stay in the trash for 30 days. *Trash* next to *Select* opens it, on each page for its own kind. There you can restore them or delete them for good.

A game comes back with its preset and picture. If you deleted the preset of a game, the game gets it back once you restore the preset.

![Choosing presets to delete them at once](select.png)

## Sharing presets

**To share one,** open *Share* in its ⋮ menu:

- *Save as File…* makes a file others can import.
- *Copy as Text* gives readable text, ready for Discord or a forum post.
- *Copy as JSON* gives plain JSON.
- *Share with Community…* offers it for the [Community Library](#offering-your-own).

**To add presets from others,** use *Paste Text…* or *Import File…* on the *Presets* page. You can paste anything you copied, even a whole forum thread: Understeer finds every preset in it, shows the values and lets you pick which ones to add.

If you already have a preset with the same name, you see what differs and choose to replace it or keep both. Only known settings within their ranges are taken, so pasted text can't do anything else. A replaced preset keeps your note, and its old values as a [previous version](#previous-versions).

## Community Library

Presets that others shared, built into the app since Understeer 2.4.0. It is still experimental, and I want to develop it further with the feedback of the community. Ideas and bug reports are welcome in the [issue tracker](https://github.com/JamDaBam/Understeer/issues).

![Community Library with search, filters and how each preset's wheelbase compares, shown with made-up example entries](library.png)

### Browsing

Open it with *Community Library…* on the *Presets* page. You need no account. Search the presets, filter them by game, wheelbase and tag, or tick *Only my wheelbase*.

The catalog comes from [Understeer-Presets](https://github.com/JamDaBam/Understeer-Presets). Without a connection you see the one loaded last. Entries marked *Example* only show what the library looks like and are not recommended setups.

### Importing

1. Open a preset to see its author, game, wheelbase and values, and whether it was made on the same model as yours.
2. Click *Import Preset* and confirm. For another or an unknown wheelbase model, you also confirm that you checked the values.
3. The preset is now among yours. Nothing is written to the wheelbase until you apply it yourself.

Only settings Understeer knows are imported, within their ranges.

> **Check the values even if the model matches.** Variants of a model can differ, the values aren't checked against your wheelbase, and the attached steering wheel is currently not taken into account.

### Offering your own

1. Choose *Share → Share with Community…* in the ⋮ menu of a saved preset.
2. Fill in name, game, wheelbase, author name and description. Tags are optional.
3. Understeer checks the entry and shows it for review.
4. *Continue on GitHub…* opens the [submission form](https://github.com/JamDaBam/Understeer-Presets/issues/new?template=community-preset.yml) in your browser, already filled in.
5. Submit the form there. This needs a GitHub account.

Good to know before you continue on GitHub:

- The entry is part of the address of that page, so GitHub receives it as soon as the page opens. Understeer itself sends nothing else.
- No issue and no catalog entry is made until you submit the form, and each submission is checked before it appears in the catalog.
- Shared presets are public under CC0.

## Games

Give each game a preset on the *Games* page. With *Auto-apply* on, Understeer applies it once when the game starts.

![Games page with a preset for each game and BeamNG.drive running](games.png)

### When the preset is applied

Understeer has to be running, the wheelbase has to be connected, and its settings have to be changeable at that moment. For example, they are not while the read-only setup *Auto* is selected.

| Situation | Applied by itself? |
|---|---|
| The game starts while Understeer runs | Yes, once |
| The game is already running when Understeer starts | Yes, this counts as the game starting |
| You connect or switch on the wheelbase while the game runs | No |
| The settings become changeable while the game runs | No |

Where the answer is no, apply the preset yourself, e.g. from the *Presets* menu.

A game that is gone for less than 10 seconds and comes back doesn't count as started again, as some launchers restart it. If Steam starts it anew, or you click *Start*, it counts at once.

If the preset set for a game no longer exists, Understeer tells you when the game starts, also with a notification of the desktop. Choose another one on the *Games* page then.

### Adding games

- **Steam games** are found by themselves, in all libraries of native, Flatpak and Snap Steam.
- **Other games** (Lutris, Heroic, Wine, native) are recognised by their program. Pick it from the running programs or choose its file. To change it later, use *Change Program…* in the ⋮ menu on the picture.

If a game has a launcher of its own, you can also choose the launcher as its program. The game then counts as running, and its preset is applied, as soon as the launcher opens. That only fits if the launcher stays open while you play. If the program you choose is already running, that doesn't count as the game starting.

### Starting games

*Start* on a tile starts the game with Steam. Its preset is applied as described above, once the program of the game runs.

Only one game can be started at a time: while one of the games on the page starts or runs, the button of that game says so and *Start* is greyed out on the others. If a started game isn't seen running within 30 seconds, e.g. because its launcher is still open, *Start* can be clicked again.

- **Steam games** can be started right away.
- **Other games** have to be in Steam as a non-Steam game (in Steam: *Games → Add a Non-Steam Game to My Library*). The button says *Set Up…* at first: click it and choose which entry in Steam is this game. From then on it says *Start*. If the entry is removed from Steam, the button says *Set Up…* again. To change the entry later, use *Choose Steam Entry…* in the ⋮ menu on the picture.

Without any non-Steam game in Steam, the tiles of other games have neither button.

### Pictures

Covers of Steam games come from Steam's local cache. Downloading missing ones is optional and off by default: *Preferences → Games → Download Missing Covers*.

You can give any game a picture of your own, or choose one from [SteamGridDB](https://www.steamgriddb.com) with your free personal API key.

## Running in the background

With *Preferences → General → Run in the Background*, Understeer keeps running when you close its window, so it can still apply the presets of your games. *Start at Login* starts it this way when you log in.

An icon in the system tray shows that it is running:

- Click it to open the window.
- Its menu applies a preset without opening the window, or quits Understeer.

The tray icon works in KDE Plasma, Cinnamon, XFCE and others, and in GNOME with the AppIndicator extension.

When a game starts, a notification tells you whether its preset was applied. You can switch this off under *Preferences → Games*.

If no wheelbase was connected when the game started, or when you chose a preset in the tray menu, the preset isn't written once you connect it: that could change the force while you hold the wheel. A notification offers it instead. *Apply Now* in it applies the preset without opening the window. For the preset of a game it is only offered while the game runs, and not if you switched the notifications off.

To quit completely, use *Quit* in the tray menu or the main menu (Ctrl+Q).

## Your hardware

*Preferences → Wheelbase* shows your wheelbase, the steering wheel on it and their firmware versions. *Device Details* adds the device name, the USB vendor and product ID and the version and build of the kernel driver.

![Hardware information in the preferences: wheelbase, steering wheel, firmware and device details. Example data of a simulated wheelbase, not measured on real hardware](hardware.png)

If something is missing, Understeer says why:

- The installed driver doesn't offer it. The wheelbase firmware needs hid-fanatecff 0.2.3; the steering wheel and its firmware need its current `master`, see [which driver you need](driver-and-permissions.md#which-driver-you-need).
- It isn't available right now, e.g. because no steering wheel is attached.
- It is unknown, e.g. a steering wheel Understeer has no name for.

Firmware versions are shown exactly as the driver reports them.

The copy button next to *Hardware* copies everything as a table for a GitHub issue, without serial numbers, USB ports or anything about you.

### Pedal rumble test

*Pedal Rumble Test* on the same page makes the motors in the pedals vibrate once. Set the strength for throttle and brake and the duration, then click *Send*.

It works with ClubSport V3 pedals connected by USB and with pedals on a CSL Elite wheelbase that have rumble motors. It is greyed out if the driver offers no rumble for your hardware.

## Steering wheel display

Some steering wheels have an LED display. Understeer can show text on it, if it has write access to the `display` file of hid-fanatecff. The driver's udev rule allows this for its group, usually `games`.

It can show digits, all letters except K, M, V, W and X, and `- _ [ ]`. A point or comma after a character lights its point. A game that uses the display replaces the text.

### Testing the display

The driver can't tell whether your steering wheel has a display. To find out, open *Preferences → Wheelbase → Steering Wheel Display Test* and click *Show*: `888` lights every segment. *Clear* turns them off again.

Nothing is written until you click one of the buttons. The text stays when Understeer closes.

### Showing the preset name

*Preferences → Wheelbase → Show Preset Name on Wheel Display* is off by default. With it, the display shows a short form of the name when you apply a preset yourself, in the window or from the tray menu.

The short form is the first three characters the display can show. Accents are dropped; spaces and other characters are left out:

| Preset | Display |
|---|---|
| *Rally 1* | `Ral` |
| *F1 2024* | `F12` |

If the name has no character it can show, the display is cleared.

The name is sent once the preset is confirmed as applied. If the preset waits for *Apply*, that is after you clicked it. The display is left unchanged when:

- a game's preset is applied automatically,
- you switch slots, also to one whose preset becomes active again,
- the preset couldn't be confirmed,
- Understeer wrote the same text last.

The name can also disappear, because a game or the wheelbase's own menu uses the display. Understeer can't see that, so applying the same preset again may not bring the name back.

## Diagnostics

Check your hardware without starting a game. Nothing here changes a setting.

### Axes: the health check

The health check covers the steering and every axis you gave a role on the *Pedals & Paddles* tab.

1. Turn the wheel to both ends and press each pedal fully down once.
2. Take your hands and feet off and click *Measure Rest Values*. This takes three seconds.
3. Look at the colour of the tiles:
   - **Green:** The axis was moved through its whole range.
   - **Orange:** There may be a fault.

A tile turns orange for example if:

- a pedal never reaches full travel,
- a pedal doesn't come back to 0 %,
- a pedal jitters at rest, often because of a dirty potentiometer or a drifting load cell,
- the wheel moves although nobody touches it.

*Report a Problem* adds the results, so a report shows whether the hardware measures cleanly.

![Health check on the Axes tab of Diagnostics: steering and throttle ready, the brake doesn't reach full travel](diagnostics.png)

For a closer look, the tab shows the raw and normalized value of every axis, the range the device reports, the range seen since the last reset, and flat, fuzz and resolution.

### Buttons

Every button is a numbered cell. It is lit while you hold the button and green once you pressed it. You also see its name, its code and the number games see (SDL).

### LEDs

Switch the rev and flag LEDs one by one, show the colours of RGB LEDs, or run a short test you can stop at any time. LEDs your hardware doesn't have aren't shown. When you leave the tab, the LEDs are set back as they were.

This needs write access to the LED files of hid-fanatecff. The driver's udev rule allows it for its group, usually `games`.

## Appearance and language

Under *Preferences → General* you can choose:

- the size of the tiles: *Full* or *Compact*,
- light, dark or system colours,
- a theme: Standard, Carbon, Midnight or Pit Lane,
- an accent colour and the corner radius (3 px by default),
- the language: English or German, by default the one of your system.

More languages can be added easily, see [Translations](development.md#translations).

## Moving to another computer

1. On the old computer, choose *Preferences → Data → Export…*. This saves your presets, your games with their pictures and your settings as one ZIP file.
2. On the new computer, choose *Import…* on the same page.
3. Enter your SteamGridDB API key again if you use one: it is left out of the export.

> Exports made with Understeer 2.4.0 or older can still contain your API key, so don't share those.

## Reporting problems

1. Choose **Report a Problem…** in the main menu. You also find it under *Preferences → Data*, under *About Understeer → Report an Issue* and on every error message.
2. Write what happened and click **Open on GitHub**. A [new issue](https://github.com/JamDaBam/Understeer/issues/new?template=bug_report.yml) opens in your browser, already filled in.
3. Check it and submit it. This needs a GitHub account.

The report contains the versions, your wheelbase and steering wheel (USB IDs, firmware, driver build), the access rights, whether the presets you applied were read back as written, and the end of the log. Your user name and home folder are left out, and nothing is sent until you submit the issue. The report is also put on the clipboard.

Ideas are welcome too: choose *Suggest an idea* under [New issue](https://github.com/JamDaBam/Understeer/issues/new/choose).

### The log file

Understeer writes a log for every session to `~/.local/state/Understeer/understeer.log` and keeps the previous one as `understeer.previous.log`. It records the wheelbase, the driver version, the access rights of the tuning settings and every value written, including the reason when the driver rejects one. If a value of a preset is read back otherwise after it was written, that is recorded too. Next to the log, `answers.json` holds the values your wheelbase last reported, so Understeer still knows after a restart which value it didn't take.

If you are asked for the whole file, open its folder with *Preferences → Data → Log File → Show Folder* and drag it into the issue.
