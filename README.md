# Understeer

A modern, GTK4/Libadwaita graphical utility for adjusting Fanatec wheelbases and hardware settings on Linux. This application hooks into the settings exposed by the `hid-fanatecff` kernel driver via `sysfs`.

![Understeer screenshot](docs/screenshot.png)

## Features

- **Community Library (new in 2.4.0):** Browse presets that others shared online, look at their values and whether they were made on your wheelbase model, and import the ones you like; or offer one of yours for the catalog. Still experimental, see [Community Preset Library](#community-preset-library).
- **Live tuning:** Changes reach the wheelbase while you move a control, so you feel them immediately. Undo single settings or everything since loading. Switching the slot or changing a value on the wheelbase shows up in the app right away.
- **Everything on one view:** *Tuning* shows the live steering angle and pedals on top and all settings below in three tabs: steering & force feedback, wheel feel, pedals & paddles. Rarely changed signal settings are folded away. *Presets*, *Games* and *Diagnostics* are one click away in the header bar; everything else is in the *Preferences* (main menu or Ctrl+,).
- **Live input display:** See the current steering angle and how far each pedal is pressed, including the maximum reached. Useful to find the brake force you need for 100 %.
- **Wheel & force feedback:** Steering angle with quick select, force feedback strength, force/spring/damper effects, scaling, intensity and interpolation.
- **Wheel feel:** Natural damper, friction and inertia, wheel vibration and drift mode.
- **Pedals:** Load cell brake force, brake level LED and FullForce, plus a rumble test for ClubSport V3 / CSL Elite pedals.
- **Steering wheel display test:** Not every steering wheel has an LED display, and the driver can't tell. *Preferences → Wheelbase* shows a short text on it (`888` lights every segment) and clears it, so you can see whether yours has one and Understeer can write to it. Nothing is written until you click *Show* or *Clear*, and the text stays when Understeer closes; a game that uses the display replaces it. Shown are digits, letters except K, M, V, W and X, `- _ [ ]`, and a point or comma after a character lights its point. Needs write access to the `display` file of hid-fanatecff (its udev rule allows it for its group, usually `games`).
- **Standard or Advanced tuning menu:** *Preferences → Wheelbase* shows which tuning menu the wheelbase has on its display and switches it: Advanced has all settings and the tuning slots, Standard a short menu without them. Understeer changes the settings in both, so this is only needed to use the tuning slots. In Standard mode the slot menu offers the two setups of that menu, *Auto* and *Custom* (e.g. A SET and C SET), which can be named under *Slot Names in the Standard Menu*; *Slot Names* names Auto and slots 1–5 of the Advanced menu. Understeer remembers the slot last used in each mode and goes back to it after switching, also when the menu is switched on the wheelbase; in Advanced mode the slot menu shows *Auto* while the wheelbase is on that setup. Switching the menu on the wheelbase is followed right away. Shown when the driver offers it (hid-fanatecff 0.1.1 or newer); from Understeer 2.4.0, switching needs the tuning interface of hid-fanatecff 0.3.0 or newer (see [Prerequisites](#prerequisites)).
- **Preset name on the wheel display:** Optional, off by default (*Preferences → Wheelbase → Show Preset Name on Wheel Display*). When you apply a preset yourself, in the window or from the tray menu, and its application is confirmed, the steering wheel display shows the first three characters of its name that it can show: accents are dropped, spaces and characters it can't show (K, M, V, W, X, ...) are left out, e.g. *Rally 1* → `Ral`, *F1 2024* → `F12`. A name with nothing it can show clears the display instead. No preset name is sent while a preset waits for *Apply*; once you click *Apply* and the application is confirmed, its name is shown too. When a game's preset is applied automatically, Understeer leaves the display unchanged. It does the same when you switch slots, also when returning to a slot whose preset is active again (switching in its own menu, the wheelbase uses the display itself and may cover the name). Nothing is written for an unconfirmed application or when the same text is what Understeer wrote last. A game that uses the display replaces the name; as Understeer can't see that, applying the same preset again may not bring the name back.
- **Tuning slots & presets:** Switch between the 5 tuning slots of the wheelbase, name them like on its display, and keep named presets for your games. Apply a preset with one click (its values are then what Undo goes back to), save your changes back into it, rename it with the pencil next to its name, and look at its values first in its ⋮ menu (what differs from your current settings is marked); before a preset is overwritten, Understeer lists every setting that changes in it (e.g. 70 % → 85 %). Quitting or applying a preset with unsaved changes to the active preset asks whether to save them first. Balanced sim racing defaults are built in. A preset chosen while the wheelbase is off isn't written by itself once you switch it on: apply it then with the button in the message or with *Apply “…”* in the *Presets* menu. After the wheelbase was off, the preset applied before is marked with *?* until its values have been read again; if one differs, the mark stays. A preset belongs to the slot it was applied in: after switching slots, here or on the wheelbase, the preset last applied in the new slot is active again (or none), so another slot's values are never offered for saving into it. *Remove “…” from Slot* in the *Presets* menu takes the active preset out of the slot again: its values stay on the wheelbase and the preset stays as it is.
- **Deleting and the trash:** *Select* on the *Presets* and *Games* page lets you pick several tiles and delete them at once; one is deleted from its ⋮ menu. Nothing is gone right away: the message offers *Undo*, and deleted presets and games stay in the trash for 30 days. *Trash* next to *Select* opens it, on each page for its own kind; there you can restore them or delete them for good. A game comes back with its preset and picture; a game that uses a deleted preset gets it back once the preset is restored.
- **Folders for presets:** Several presets for one game, e.g. for drifting, crawling and rally in BeamNG.drive? Make a folder with *New Folder…* on the *Presets* page and drag presets onto it, or drop a preset on *New Folder…* to make one with it. While you drag, the page scrolls near its top and bottom edge. The *Presets* menu and the tray menu show each folder as a submenu.
- **Finding presets:** Type into the search on the *Presets* page to see only the presets whose name or folder matches. The search and the buttons next to the heading stay in place while the presets scroll.
- **Share presets:** Found the perfect setup? Share it with others. *Share* in the ⋮ menu of a preset saves it as a file or copies it as readable text, ready for Discord or a forum post, or as plain JSON. Got presets from someone else? *Paste Text…* on the *Presets* page takes anything you copied, even a whole forum thread: Understeer finds every preset in it, shows their values and lets you pick which ones to add. If you already have one with the same name, you see what differs and choose to replace it or keep both. Only known settings within their ranges are taken, so pasted text can't do anything else. *Import File…* does the same with files.
- **Moving to another computer:** *Preferences → Data* exports presets, games with their pictures and your settings into one ZIP file and imports them on the other computer. Your SteamGridDB API key is left out: enter it again there. Exports made with Understeer 2.4.0 or older can still contain it, so don't share those.
- **Plug and play:** Switch the wheelbase on or plug it in while Understeer is open, it is found by itself.
- **Presets per game:** Give each game a preset on the *Games* page. While Understeer runs, it applies the preset once when the game starts. For that, the wheelbase has to be connected and its settings have to be changeable at that moment; a connected wheelbase alone is no guarantee (e.g. the setup *Auto* is read-only). A game already running when Understeer itself starts counts as starting then. Later, while the game is running, Understeer doesn't apply the preset by itself, neither when you switch on, plug in or reconnect the wheelbase nor when its settings become changeable again: apply the preset yourself then, e.g. from the *Presets* menu. Steam games (native, Flatpak or Snap Steam, all libraries) are found automatically and shown with their cover. Other games (Lutris, Heroic, Wine, native) are recognised by their program: pick it from the running programs or choose its file. Covers come from Steam's local cache; downloading missing ones is optional and off by default. Any game can get its own picture, also chosen from [SteamGridDB](https://www.steamgriddb.com) with your free personal API key.
- **In the background:** Under *Preferences → General*, Understeer can keep running when you close its window, with an icon in the system tray (KDE Plasma, Cinnamon, XFCE and others; GNOME with the AppIndicator extension), and start at login. Then the presets of your games are applied without opening it first, and a notification tells you whether that worked (can be switched off under *Preferences → Games*). Click the icon to open it. Its menu applies one of your presets without opening the window and quits Understeer, as does *Quit* in the main menu (Ctrl+Q).
- **Your hardware:** *Preferences → Wheelbase* shows your wheelbase, the steering wheel on it and their firmware versions (the wheelbase firmware needs hid-fanatecff 0.2.3, the steering wheel and its firmware its current `master`, see [Prerequisites](#prerequisites)). Changing the steering wheel shows up right away. *Device Details* there show the device name, USB vendor and product ID and the kernel driver (version and build); where something is missing it says whether the installed driver doesn't offer it, it isn't available right now (e.g. no steering wheel on the wheelbase) or it is unknown (e.g. a wheel Understeer has no name for). Firmware versions are only shown as the driver reports them. The copy button next to *Hardware* copies all of it as a table for a GitHub issue, without serial numbers, USB ports or anything about you.
- **Diagnostics:** A view of its own for checking your hardware without starting a game, in three tabs. Nothing here changes a setting.
  - *Axes* shows every axis of the wheel and the pedals with its raw and normalized value, the range the device reports, the range seen since the last reset, and flat, fuzz and resolution. Its **health check** covers the steering and the axes you gave a role on the *Pedals & Paddles* tab: a tile turns green once the axis was moved through its whole range, and orange for a possible fault – a pedal that never reaches full travel, doesn't come back to 0 % or jitters at rest (often a dirty potentiometer or a drifting load cell), or a wheel that moves while it should be let go. *Measure Rest Values* takes three seconds with hands and feet off. *Report a Problem* adds the results, so a report shows whether the hardware measures cleanly.
  - *Buttons* shows every button as a numbered cell, lit while held and green once pressed, with its name, code and the number games see (SDL).
  - *LEDs* switches the rev and flag LEDs one by one, shows the colours of RGB LEDs and runs a short test that can be stopped at any time. LEDs your hardware doesn't have aren't shown; when you leave the tab, the LEDs are set back as they were. Needs write access to the LED files of hid-fanatecff (its udev rule allows it for its group, usually `games`).
- **Your look:** Every setting is a tile with its value in large type, in two sizes (*Full* or *Compact*). Under *Preferences → General* you choose light, dark or system colours, one of four themes (Standard, Carbon, Midnight, Pit Lane), an accent colour and the corner radius (3 px by default).
- **Translations:** Available in English and German, chosen automatically or under *Preferences → General*. More languages can be added easily (see below).

![Presets page with presets without a folder and in a folder](docs/presets.png)

![Values of a preset before applying it, with the settings that differ from the current ones marked](docs/preset-values.png)

![Choosing presets to delete them at once](docs/select.png)

![Community Library with search, filters and how each preset's wheelbase compares, shown with made-up example entries](docs/library.png)

![Games page with a preset for each game and BeamNG.drive running](docs/games.png)

![Health check on the Axes tab of Diagnostics: steering and throttle ready, the brake doesn't reach full travel](docs/diagnostics.png)

![Hardware information in the preferences: wheelbase, steering wheel, firmware and device details. Example data of a simulated wheelbase, not measured on real hardware](docs/hardware.png)

In a maximized window, e.g. on a Full HD or 4K screen, the pages use the width: the settings get wider tiles with longer sliders, and the Presets and Games pages show more tiles per row.

![Tuning in a maximized Full HD window with wider tiles](docs/wide.png)

## Prerequisites

This application requires the [hid-fanatecff](https://github.com/gotzl/hid-fanatecff) kernel driver to be installed and active on your system. Without it, your system will not expose the hardware tuning paths required by this interface.

> **Before you update to 2.4.0 or newer:** changing tuning values, slots and the tuning menu needs the tuning interface of hid-fanatecff 0.3.0 or newer. With an incompatible driver these writes stay locked. [Update the driver](#updating-the-driver) first, or keep the Understeer version you use now.

Which driver you need depends on the Understeer version:

| Understeer | Reading values | Changing tuning values, slots and the tuning menu |
|---|---|---|
| 2.3.3 and the betas up to 2.4.0-beta.4 | hid-fanatecff 0.1 or newer | hid-fanatecff 0.1 or newer; switching the tuning menu needs 0.1.1 |
| 2.4.0 (and its betas from 2.4.0-beta.5) and newer | hid-fanatecff 0.1 or newer | the tuning interface of hid-fanatecff 0.3.0 or newer (tested with 0.3.2) |

From 2.4.0, Understeer looks at the tuning interface the driver offers, not at its version number, so a driver that reports no version is not treated as incompatible for that. If the interface is older, contradictory or can't be checked, a banner says so: tuning sliders and quick values, slot and tuning menu switching, applying presets, *Apply* and *Undo* are locked, while values can still be read and saved as a preset. Older drivers may number the tuning slots differently from the wheelbase, so Understeer shows no tuning slot then. Functions that don't use the tuning interface, such as the display test, keep their own checks.

The firmware version of the wheelbase needs hid-fanatecff 0.2.3 or newer. The steering wheel, its firmware and its LEDs need the current `master` of hid-fanatecff (October 2026 or newer); there is no numbered release with them yet. What a driver doesn't offer is left out.

Understeer is developed and tested with a CSL DD and a Podium Steering Wheel GT (firmware 8). Earlier testing used wheelbase firmware 1537. The real-hardware tests for 2.4.0 used firmware 2305 with hid-fanatecff 0.3.2 and covered reading, switching slots and the tuning menu, undo, and saving and applying presets, not every function. Other Fanatec hardware should work as far as hid-fanatecff supports it, but hasn't been tried by me.

The AppImage uses Python 3 with PyGObject, GTK 4 and Libadwaita 1.5 or newer from your system, as found for example in Ubuntu 24.04, Fedora 40 and Debian 13.

### Updating the driver

From 2.4.0, changing tuning values, slots and the tuning menu needs the tuning interface that hid-fanatecff introduced with 0.3.0, or a newer one compatible with it. Tested with real hardware: hid-fanatecff 0.3.2 with a CSL DD. Understeer checks the interface itself: some installations report no version number at all, and that alone doesn't make a driver incompatible.

Understeer never installs or updates the driver. To update it yourself:

1. Note the names of your tuning slots and [back up your Understeer data](#back-up-your-data).
2. Update the driver the way you installed it: through your distribution's package, or from source with DKMS or `make install`. Follow the [driver's instructions](https://github.com/gotzl/hid-fanatecff#installation) and those of your distribution; there is no single way for all of them. The `install.sh` of 0.3.2 doesn't replace a version already installed with DKMS (it stops and says so): remove the old one first.
3. Restart the computer (or reload the driver as its instructions say) and connect the wheelbase again.
4. Check what you have now:
   - **Interface:** Understeer no longer shows a banner about the tuning interface of the driver. That only means the interface fits, not that you have write access or that every function of the hardware works.
   - **Access rights:** Understeer shows no banner about write access. Otherwise see [Hardware Permissions](#hardware-permissions).
   - **Slot names:** older drivers may number the tuning slots differently from the wheelbase, so a name you gave a slot may now sit on another one.

## Installation

Download `Understeer-<version>-x86_64.AppImage` from the [latest release](https://github.com/JamDaBam/Understeer/releases/latest), make it executable (`chmod +x Understeer-*-x86_64.AppImage`) and run it.

The AppImage of a stable release contains embedded update information, which AppImage managers such as [Gear Lever](https://github.com/mijorus/gearlever) can use to find new stable releases. Understeer itself can also look for new versions (it asks once; *Preferences → General → Look for New Versions*): at start and every hour it asks GitHub for the newest version number and shows a note at the top when there is a newer one. *Update Now* there asks GitHub again before installing and downloads only the AppImage named in that fresh answer; the download must have exactly the size and SHA-256 checksum GitHub gives for it. Only then is it put in place of the old file, and Understeer restarts. *Update Now* is only offered for an AppImage in a folder only you can change (yours, and not writable for others); otherwise *Download* opens the release page, so you can update by hand.

Download Understeer only from the official GitHub repository, and only import backups from sources you trust. To be able to go back, keep the AppImage you used before.

### Test versions

Test versions (betas) are published on the [releases page](https://github.com/JamDaBam/Understeer/releases) as *Pre-release*; the [latest release](https://github.com/JamDaBam/Understeer/releases/latest) stays the stable version. They are not offered by *Look for New Versions*. A beta is installed by hand: download it from its release page yourself. A beta AppImage carries no embedded update information, so it gives AppImage managers no stable update information to follow; download a newer version yourself, and keep the AppImage you used before to go back to it by hand. With *Look for New Versions* on, a beta still shows a note once a newer stable version is out. In a version that has it, *Preferences → General → Notify About Test Versions* is optional and off by default; it works together with *Look for New Versions*. It looks once a day. Running a stable version, it tells you at most once per upcoming release series when a test version of it is out (e.g. once for all betas of 2.5.0). Running a test version, it tells you once about each newer test version (e.g. about 2.4.0-beta.3 while you use 2.4.0-beta.2). A newer stable version always comes first: while one is available, no test version is mentioned. It only opens that version's page on GitHub and never downloads or installs a test version.

### Back up your data

Do this before you update Understeer to 2.4.0 (or one of its betas), and again before you go back.

1. For an extra safeguard, use *Preferences → Data → Export…*. The export is not a full copy: it doesn't contain the trash, and importing it merges into what is there (presets and games of the same name are replaced, the rest is kept), so it doesn't restore exactly the same state.
2. Quit Understeer completely (*Quit* in the main menu or the tray menu), so that nothing keeps running in the background.
3. Copy the folder `~/.config/Understeer` to a folder that doesn't exist yet, for example:

   ```bash
   cp -a ~/.config/Understeer ~/Understeer-backup-before-update
   ```

To restore the copy, quit Understeer, rename the current `~/.config/Understeer` (don't delete it) and copy the backup back under that name.

### Going back to 2.3.3

If you can't or don't want to update the driver, you can go back to Understeer 2.3.3. It reads the presets, games and slot names of 2.4.0, but going back is not fully compatible: read the limits below first.

1. [Back up your data](#back-up-your-data).
2. In the version you use now, turn off *Preferences → General → Look for New Versions*, then quit Understeer. The setting is shared, so 2.3.3 doesn't offer 2.4.0 again. While it is on, *Update Now* in 2.3.3 would replace it with the newer version again. Turn it on again when you want updates.
3. Download `Understeer-2.3.3-x86_64.AppImage` from the [2.3.3 release page](https://github.com/JamDaBam/Understeer/releases/tag/v2.3.3) into a new folder. After an in-app update, the file you already have may still carry the old version in its name but contain the newer one, so don't go by the file name.
4. Make it executable, start it and check the version under *About Understeer*.
5. If you use *Start at Login*: autostart points to the Understeer you started last, so it follows whichever file you start.

Limits of going back:

- **Updates:** AppImage managers may offer the newer version again.
- **Write protection:** 2.3.3 doesn't lock writes through a driver with another tuning interface the way 2.4.0 does. With older drivers it may show the tuning slot shifted against the wheelbase.
- **Don't click Set Up** in 2.3.3. It installs a udev rule that lets every user of the computer write to the wheelbase. Use the [`games` group](#join-the-games-group) instead. Without write access, 2.3.3 asks for your password to write changes.
- **Editing presets:** if you save over a preset in 2.3.3, values it doesn't show on your setup and fields it doesn't know are dropped. Renaming or moving a preset in 2.3.3 keeps its values, but drops fields it doesn't know.
- **Trash:** presets you deleted in 2.4.0 don't appear in the trash of 2.3.3. Their files stay, and 2.4.0 shows them again if the 30 days aren't over yet.
- **Slot names:** after changing the driver, check them; they are kept by slot number.

## Community Preset Library

The Community Library is the most important new feature of Understeer 2.4.0: presets that others shared, built into the app. It is still experimental, and I want to develop it further based on the experience and feedback of the community.

- **Browsing:** *Community Library…* on the *Presets* page loads the catalog from [Understeer-Presets](https://github.com/JamDaBam/Understeer-Presets), which needs no account. Search the presets, filter them by game, wheelbase and tag, or tick *Only my wheelbase*. Without a connection the catalog loaded last is shown. Entries marked *Example* only show what the library looks like and are not recommended setups.
- **Importing:** A preset's page shows its author, game, wheelbase, values and whether it was made on the same model as yours. *Import Preset* adds it to your presets after you confirm, with only the settings Understeer knows, within their ranges. Nothing is written to the wheelbase until you apply the preset yourself. For another or an unknown wheelbase model you first confirm that you checked the values. A matching model doesn't mean that every value suits your wheelbase: variants of a model can differ, the values aren't checked against it, and the attached steering wheel is currently not taken into account.
- **Sharing:** *Share → Share with Community…* in the ⋮ menu of a saved preset asks for its name, game, wheelbase, author name and a description (tags are optional), checks them and shows the entry for review. *Continue on GitHub…* then opens the [submission form](https://github.com/JamDaBam/Understeer-Presets/issues/new?template=community-preset.yml) in your browser with the entry filled in. The entry travels in the address of that page, so GitHub receives it as soon as the page opens; Understeer itself sends nothing else. No issue and no catalog entry is made until you submit the form yourself (needs a GitHub account), and a submission is checked before it appears in the catalog. Shared presets are public under CC0.

Bug reports, ideas and suggestions for improvement are welcome in the [issue tracker](https://github.com/JamDaBam/Understeer/issues); a discussion or poll in the community may follow.

## Hardware Permissions

Understeer writes changes to the wheelbase live while you move a control, which needs write access to the device. Understeer uses only the permissions of the `hid-fanatecff` driver: it installs no udev rule of its own, changes no permissions and never asks for a password to write to the wheelbase. Without write access, changes are not written, and the app says so.

### Join the `games` group

The `hid-fanatecff` driver installs a udev rule (`71-fanatec.rules` with driver 0.3.2; older versions and distribution packages may use another name or folder) that is meant to give the `games` group access to the wheelbase. Which of its functions that covers, for example the LEDs or the input devices, depends on the driver and its rule. Understeer therefore looks at the actual permissions: it offers joining the group only where that would give access that is missing, and says so when joining would help for only some of it. The **Join Group** button in the app's banner (or under *Preferences → Wheelbase*) adds your user to the group after asking for your password once; you can also do it by hand:

```bash
getent group games                # check that the group exists
sudo usermod -aG games "$USER"    # add yourself to it
```

Log out and back in (or reboot), then check with `id -nG` that `games` is listed. Start Understeer again and the permission banner should be gone.

To undo it later: `sudo gpasswd -d "$USER" games`, then log out and back in.

If you are in the group and still have no write access, the driver's rule is missing or does not apply: install the driver as its README says, then connect the wheelbase again. Understeer tells you so in its banner; it doesn't change anything about it.

The live input display (current steering angle and pedal travel) reads the wheel's input devices. Whether the `games` group may read them depends on the driver's rule. If your user can't read them, *Preferences → Wheelbase* tells you whether joining the group would help, for all of them or only for some.

### Older Understeer rule

Older versions of Understeer installed their own udev rule (**Set Up**), or this README told you to: `/etc/udev/rules.d/99-fanatec-tuner.rules`. There were three versions of it. What they allow differs between the versions; all of them change access to the wheelbase beside the driver's rule, and none of them is needed any more. Understeer never changes or removes that file. Under *Preferences → Wheelbase* it tells you whether the file is one of the three versions, something else, or a file it can't check.

Such a rule stays on your system until you take it away yourself, and it can give users more write access to the wheelbase than they need. You can switch it off by hand, with administrator rights. Do that only if you know the file came from Understeer or its old README, and it is exactly one of the three versions. If a package or a configuration tool of yours manages the file, change it there instead.

**First make sure the driver's own access works** without it:

- `id -nG` lists `games`. If not, [join the group](#join-the-games-group) and log in again.
- The driver's own udev rule is installed. Look for it with `ls /etc/udev/rules.d/ /usr/lib/udev/rules.d/ | grep -i fanatec`. With driver 0.3.2 installed from source it is `/etc/udev/rules.d/71-fanatec.rules`; other driver versions and distribution packages may use another name or folder. If the only rule listed is `99-fanatec-tuner.rules`, install the driver's rule first.

**Then check the file:**

```bash
ls -l /etc/udev/rules.d/99-fanatec-tuner.rules       # a plain file: the line starts with "-"
cat /etc/udev/rules.d/99-fanatec-tuner.rules         # what it does
sha256sum /etc/udev/rules.d/99-fanatec-tuner.rules   # exactly one of the three values below
```

| Version | SHA-256 |
|---|---|
| README until July 2026 | `47e982aab0b550d20e49be5af30a4112417ffdc0c63c5b63c8ce9315811a9b3a` |
| README from July 2026, the app until November 2026 | `4594d37784a661bbf995e837eae3ed637bbd9b6b931f77ff4e0bd9a33230b357` |
| README and the app until version 2.4.0-beta.4 | `f58033f2eb28cfeb086e0933480eae8f8a9f5e293fed1068cd57976eab9ead25` |

Only if these checks pass, move the file aside instead of deleting it (udev reads only files ending in `.rules`, and `-i` asks before anything is overwritten). Then reload the udev rules and connect the wheelbase again (switch it off and on, or reconnect it):

```bash
sudo mv -i /etc/udev/rules.d/99-fanatec-tuner.rules /etc/udev/rules.d/99-fanatec-tuner.rules.disabled
sudo udevadm control --reload-rules
```

**Check the access rights afterwards:**

```bash
ls -l /sys/class/ftec_tuning/*/FF
```

With driver 0.3.2 and its rule the line shows `-rw-rw-r--` and `root games`: the group may write, others may only read. Other drivers or distributions may differ; what matters is that you can write through your group and not every user can. Also check that Understeer shows no banner about write access, and look at *Preferences → Wheelbase*: without the old rule, whether your user can read the wheel's input devices depends on the driver and your system.

To undo it, move the file back to its old name, reload the rules and reconnect the wheelbase.

Leave the file as it is if it is a link or not a plain file, if its value is none of the three (even one changed character makes a different value), or if you can't read or check it: then it is not, or can't be shown to be, a rule of an older Understeer. Understeer leaves such a file alone as well and only says what it found.

## Reporting Problems

The easiest way: choose **Report a Problem…** in the main menu (also under *Preferences → Data*, *About Understeer → Report an Issue* and on every error message). Write what happened, then click **Open on GitHub**. Understeer opens a [new issue](https://github.com/JamDaBam/Understeer/issues/new?template=bug_report.yml) with the versions, your wheelbase and steering wheel (USB IDs, firmware, driver build), its access rights and the end of the log already filled in. Your user name and home folder are left out, and nothing is sent until you submit the issue on GitHub (you need a GitHub account). The report is also put on the clipboard. Ideas are welcome too: on GitHub, choose *Suggest an idea* under [New issue](https://github.com/JamDaBam/Understeer/issues/new/choose).

Understeer writes a log file for every session to `~/.local/state/Understeer/understeer.log`; the one of the previous start is kept as `understeer.previous.log`. It records the wheelbase, the driver version, the access rights of the tuning settings and every value written, including the reason when the driver rejects one. If you are asked for the whole file, open its folder under *Preferences → Data → Log File* and drag it into the issue.

## Translations

Understeer uses your system language when a translation is available and falls back to English otherwise. You can also pick a language under *Preferences → General*. Translations are plain gettext `.po` files in [`locale/`](locale/), so tools like Poedit or Weblate can edit them. `locale/en.po` keeps the English text unchanged; it makes sure English is used when it comes first in your language list (for example `LANGUAGE=en_US:de`).

To add a language:

1. Copy `locale/understeer.pot` to `locale/<code>.po`, for example `locale/fr.po`.
2. Fill in every `msgstr`. Keep placeholders such as `{name}` or `{n}` unchanged.
3. Add the language's own name to `LANGUAGE_NAMES` in [`understeer/i18n.py`](understeer/i18n.py), for example `"fr": "Français"`, so it shows up in the language menu.
4. Test it with `LANGUAGE=fr python3 -m understeer`.

After changing text in the code, run `python3 tools/update_translations.py`. It updates the template and adds new strings to every `.po` file while keeping existing translations.

## Development

Run the app from a checkout with `python3 -m understeer` (needs PyGObject with GTK 4 and Libadwaita 1.5 or newer). The code lives in the `understeer/` package:

| Module | Contents |
|---|---|
| `settings.py` | The settings shown in the app (sysfs attribute, range, tab, description) |
| `device.py` | Finding the wheelbase, reading and writing sysfs, the mode of the tuning menu, permission hints and joining the `games` group |
| `display.py` | Which text the steering wheel display can show, and writing or clearing it |
| `capabilities.py` | Which hardware functions the wheelbase, wheel and pedals offer (`python3 -m understeer.capabilities` shows them) |
| `inputs.py` | Live steering angle and pedal travel from `/dev/input/event*` |
| `config.py` | Presets and app settings in `~/.config/Understeer/` |
| `sharing.py` | Sharing presets as a file or text, and finding presets in pasted text |
| `trash.py` | The trash for deleted presets and games |
| `names.py` | Long names cut short for menus and messages |
| `games.py` | Installed Steam games, their covers and which games are running |
| `steamgriddb.py` | Searching covers on SteamGridDB |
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

Run the tests with `python3 -m pytest` (needs pytest, for example `sudo apt install python3-pytest`). They use a fake sysfs and temporary folders, so no wheelbase or password is needed. One test runs the whole app on an invisible screen; it needs Xvfb (`sudo apt install xvfb`) and is skipped without it.

The screenshots in `docs/` are made the same way: `python3 tools/screenshots.py` runs Understeer with a fake wheelbase and example presets and games in a home folder of its own and saves them, in a 1040 px window and one in a maximized Full HD window. Your configuration isn't touched; only the covers of the example games are copied from your Steam cache, if it has them.
GitHub runs them on every push and pull request, and a release is only built when they pass.

To release a version, first add it with its changes (in English and German, see the comment there) to `<releases>` in `io.github.JamDaBam.Understeer.metainfo.xml`, then push a tag like `v1.9.0` on a commit that is already on `main`; the release build refuses a tag on any commit not in the history of `main`. The app opens these notes as *What's New* after an update (also in the main menu), and the release build takes the GitHub release notes from there; without them it stops.

### Build tools

`build.sh` packs the AppImage with [appimagetool](https://github.com/AppImage/appimagetool) and the [type 2 runtime](https://github.com/AppImage/type2-runtime), both from their `continuous` releases. Those addresses are moving upstream references, so `build.sh` pins the exact files by their SHA-256 (`TOOL_SHA256`, `RUNTIME_SHA256`). It downloads a tool only when the file is missing, into a temporary file that takes the tool's name only once its checksum matches, checks both tools again right before appimagetool runs and hands it the runtime with `--runtime-file`, so it downloads none of its own. A file with another checksum stops the build: a changed download is left under a `.download.*` name and never used, and a wrong file already there is neither used nor replaced (move it away to download it again).

So a new upstream build makes the build fail on purpose. To take it, review the new file, put its SHA-256 into `build.sh`, run the tests and build and check an AppImage before releasing with it. The checksum only shows that the file is the one that was reviewed, not who made it; it doesn't keep upstream from removing the file, and the builds are not bit-for-bit reproducible.

The GitHub Actions the workflows use are pinned to full commit SHAs, with their version in a comment. To update one, check on the official repository which commit the new release tag points to, then change the SHA and the comment together.

## Credits & License

- Understeer started as a fork of [SimPower (FanatecLinux)](https://github.com/BenryBoi/FanatecLinux) by BenryBoi and has since been rewritten as its own project. Thanks for the starting point!
- The tuning settings come from the [hid-fanatecff](https://github.com/gotzl/hid-fanatecff) kernel driver by gotzl and its contributors.
- Game covers come from Steam and, if you enter your own API key, from [SteamGridDB](https://www.steamgriddb.com).

Understeer is free software under the [GNU General Public License v3.0](LICENSE).

*Disclaimer: This software is provided as-is. I am not responsible for any damage to hardware or personal injury resulting from misconfigured settings. Use at your own risk.*
