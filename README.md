# Understeer

A modern GTK4/Libadwaita app for tuning Fanatec wheelbases on Linux. It uses the settings the [hid-fanatecff](https://github.com/gotzl/hid-fanatecff) kernel driver offers.

![Understeer screenshot](docs/screenshot.png)

## Features

- **Live tuning:** Changes reach the wheelbase as soon as you let go of a control, with undo for single settings or everything.
- **Live input display:** See the steering angle and how far each pedal is pressed.
- **Presets:** Keep named presets in folders, add notes, compare them with each other or with your current settings, go back to earlier versions of a preset, and share them as a file or text.
- **Community Library (experimental):** Browse and import presets others shared, or offer one of yours.
- **Presets per game:** Understeer applies a game's preset once when the game starts, if the wheelbase is connected and its settings can be changed at that moment. It can run in the background with a tray icon for that. If the wheelbase is only connected later, a notification offers the preset.
- **Start games:** Start your Steam games, and other games added to Steam, from the *Games* page.
- **Tuning slots and menu:** Switch and name the tuning slots, and choose the Standard or Advanced tuning menu.
- **Diagnostics:** Check axes, pedals, buttons and LEDs without starting a game.
- **Your look:** Light or dark, four themes and an accent colour. The app is available in English and German.

The [user guide](docs/user-guide.md) describes all of it in detail, with more screenshots.

## Prerequisites

- The [hid-fanatecff](https://github.com/gotzl/hid-fanatecff) kernel driver, installed and active. Changing values needs the tuning interface of version 0.3.0 or newer; reading them works from 0.1.
- Python 3 with PyGObject, GTK 4 and Libadwaita 1.5 or newer, as found for example in Ubuntu 24.04, Fedora 40 and Debian 13.

Understeer is developed and tested with a CSL DD. Other Fanatec hardware should work as far as the driver supports it, but hasn't been tried by me. See [which driver you need](docs/driver-and-permissions.md#which-driver-you-need) and [tested hardware](docs/driver-and-permissions.md#tested-hardware).

### Updating the driver

If Understeer says that changes are locked because of the tuning interface, the driver is too old or its interface can't be checked. Understeer never updates the driver itself: [how to update it](docs/driver-and-permissions.md#updating-the-driver).

## Installation

1. Download `Understeer-<version>-x86_64.AppImage` from the [latest release](https://github.com/JamDaBam/Understeer/releases/latest). Use only this official repository.
2. Make it executable (`chmod +x Understeer-*-x86_64.AppImage`) and run it.
3. If a banner says that write access is missing, see [Hardware Permissions](#hardware-permissions).

Understeer can look for new versions itself. How that works, and how to try betas, is described under [updates and test versions](docs/updating.md).

### Hardware Permissions

Understeer writes to the wheelbase with the permissions of the driver, which usually gives them to the `games` group. Click **Join Group** in the app's banner, or add yourself by hand, then log out and back in:

```bash
sudo usermod -aG games "$USER"
```

More on this, also if it doesn't help: [Hardware permissions](docs/driver-and-permissions.md#hardware-permissions).

## Updating from 2.3.3 or older

- **Before you update:** [Back up your data](docs/updating.md#back-up-your-data) and check the driver: with one that is too old for 2.4.0, you can't change values any more until you [update it](#updating-the-driver).
- **Going back to 2.3.3:** Possible if you can't or don't want to update the driver, but with limits. Read [how to go back](docs/updating.md#going-back-to-233) first.
- **Older Understeer rule:** Older versions installed a udev rule, `/etc/udev/rules.d/99-fanatec-tuner.rules`. It isn't needed any more, but stays until you take it away yourself: [how to check it and switch it off](docs/driver-and-permissions.md#older-understeer-rule).

## Help and Contributing

- **Problems:** Choose **Report a Problem…** in the main menu. It fills in a GitHub issue for you, and nothing is sent until you submit it ([details](docs/user-guide.md#reporting-problems)).
- **Ideas:** Choose *Suggest an idea* under [New issue](https://github.com/JamDaBam/Understeer/issues/new/choose).
- **Translations:** Adding a language takes one `.po` file and one line of code: [Translations](docs/development.md#translations).
- **Development:** Run the app with `python3 -m understeer` and the tests with `python3 -m pytest`. Code overview, releases and [build tools](docs/development.md#build-tools): [Development](docs/development.md).

## Credits & License

- Understeer started as a fork of [SimPower (FanatecLinux)](https://github.com/BenryBoi/FanatecLinux) by BenryBoi and has since been rewritten as its own project. Thanks for the starting point!
- The tuning settings come from the [hid-fanatecff](https://github.com/gotzl/hid-fanatecff) kernel driver by gotzl and its contributors.
- Game covers come from Steam and, if you enter your own API key, from [SteamGridDB](https://www.steamgriddb.com).

Understeer is free software under the [GNU General Public License v3.0](LICENSE).

*Disclaimer: This software is provided as-is. I am not responsible for any damage to hardware or personal injury resulting from misconfigured settings. Use at your own risk.*
