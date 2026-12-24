# Updating, test versions and going back

How Understeer updates itself, and how to keep your data safe when you change versions.

- [Updates](#updates)
- [Test versions](#test-versions)
- [Back up your data](#back-up-your-data)
- [Going back to 2.3.3](#going-back-to-233)

## Updates

The AppImage of a stable release contains embedded update information, which AppImage managers such as [Gear Lever](https://github.com/mijorus/gearlever) can use to find new stable releases. Understeer itself can also look for new versions (it asks once; *Preferences → General → Look for New Versions*): at start and every hour it asks GitHub for the newest version number and shows a note at the top when there is a newer one. *Update Now* there asks GitHub again before installing and downloads only the AppImage named in that fresh answer; the download must have exactly the size and SHA-256 checksum GitHub gives for it. Only then is it put in place of the old file, and Understeer restarts. *Update Now* is only offered for an AppImage in a folder only you can change (yours, and not writable for others); otherwise *Download* opens the release page, so you can update by hand.

Download Understeer only from the official GitHub repository, and only import backups from sources you trust. To be able to go back, keep the AppImage you used before.

## Test versions

Test versions (betas) are published on the [releases page](https://github.com/JamDaBam/Understeer/releases) as *Pre-release*; the [latest release](https://github.com/JamDaBam/Understeer/releases/latest) stays the stable version. They are not offered by *Look for New Versions*. A beta is installed by hand: download it from its release page yourself. A beta AppImage carries no embedded update information, so it gives AppImage managers no stable update information to follow; download a newer version yourself, and keep the AppImage you used before to go back to it by hand. With *Look for New Versions* on, a beta still shows a note once a newer stable version is out. In a version that has it, *Preferences → General → Notify About Test Versions* is optional and off by default; it works together with *Look for New Versions*. It looks once a day. Running a stable version, it tells you at most once per upcoming release series when a test version of it is out (e.g. once for all betas of 2.5.0). Running a test version, it tells you once about each newer test version (e.g. about 2.4.0-beta.3 while you use 2.4.0-beta.2). A newer stable version always comes first: while one is available, no test version is mentioned. It only opens that version's page on GitHub and never downloads or installs a test version.

## Back up your data

Do this before you update Understeer to 2.4.0 (or one of its betas), and again before you go back.

1. For an extra safeguard, use *Preferences → Data → Export…*. The export is not a full copy: it doesn't contain the trash, and importing it merges into what is there (presets and games of the same name are replaced, the rest is kept), so it doesn't restore exactly the same state.
2. Quit Understeer completely (*Quit* in the main menu or the tray menu), so that nothing keeps running in the background.
3. Copy the folder `~/.config/Understeer` to a folder that doesn't exist yet, for example:

   ```bash
   cp -a ~/.config/Understeer ~/Understeer-backup-before-update
   ```

To restore the copy, quit Understeer, rename the current `~/.config/Understeer` (don't delete it) and copy the backup back under that name.

## Going back to 2.3.3

If you can't or don't want to update the driver, you can go back to Understeer 2.3.3. It reads the presets, games and slot names of 2.4.0, but going back is not fully compatible: read the limits below first.

1. [Back up your data](#back-up-your-data).
2. In the version you use now, turn off *Preferences → General → Look for New Versions*, then quit Understeer. The setting is shared, so 2.3.3 doesn't offer 2.4.0 again. While it is on, *Update Now* in 2.3.3 would replace it with the newer version again. Turn it on again when you want updates.
3. Download `Understeer-2.3.3-x86_64.AppImage` from the [2.3.3 release page](https://github.com/JamDaBam/Understeer/releases/tag/v2.3.3) into a new folder. After an in-app update, the file you already have may still carry the old version in its name but contain the newer one, so don't go by the file name.
4. Make it executable, start it and check the version under *About Understeer*.
5. If you use *Start at Login*: autostart points to the Understeer you started last, so it follows whichever file you start.

Limits of going back:

- **Updates:** AppImage managers may offer the newer version again.
- **Write protection:** 2.3.3 doesn't lock writes through a driver with another tuning interface the way 2.4.0 does. With older drivers it may show the tuning slot shifted against the wheelbase.
- **Don't click Set Up** in 2.3.3. It installs a udev rule that lets every user of the computer write to the wheelbase. Use the [`games` group](driver-and-permissions.md#join-the-games-group) instead. Without write access, 2.3.3 asks for your password to write changes.
- **Editing presets:** if you save over a preset in 2.3.3, values it doesn't show on your setup and fields it doesn't know are dropped. Renaming or moving a preset in 2.3.3 keeps its values, but drops fields it doesn't know.
- **Trash:** presets you deleted in 2.4.0 don't appear in the trash of 2.3.3. Their files stay, and 2.4.0 shows them again if the 30 days aren't over yet.
- **Slot names:** after changing the driver, check them; they are kept by slot number.
