# Driver and permissions

What Understeer needs from the [hid-fanatecff](https://github.com/gotzl/hid-fanatecff) kernel driver, how to update it and how to get write access to the wheelbase.

- [Which driver you need](#which-driver-you-need)
- [Tested hardware](#tested-hardware)
- [Values lost while writing](#values-lost-while-writing)
- [Updating the driver](#updating-the-driver)
- [Hardware permissions](#hardware-permissions)
- [Older Understeer rule](#older-understeer-rule)

## Which driver you need

This application requires the [hid-fanatecff](https://github.com/gotzl/hid-fanatecff) kernel driver to be installed and active on your system. Without it, your system will not expose the hardware tuning paths required by this interface.

> **Before you update to 2.4.0 or newer:** changing tuning values, slots and the tuning menu needs the tuning interface of hid-fanatecff 0.3.0 or newer. With an incompatible driver these writes stay locked. [Update the driver](#updating-the-driver) first, or keep the Understeer version you use now.

Which driver you need depends on the Understeer version:

| Understeer | Reading values | Changing tuning values, slots and the tuning menu |
|---|---|---|
| 2.3.3 and the betas up to 2.4.0-beta.4 | hid-fanatecff 0.1 or newer | hid-fanatecff 0.1 or newer; switching the tuning menu needs 0.1.1 |
| 2.4.0 (and its betas from 2.4.0-beta.5) and newer | hid-fanatecff 0.1 or newer | the tuning interface of hid-fanatecff 0.3.0 or newer (tested with 0.3.2) |

From 2.4.0, Understeer looks at the tuning interface the driver offers, not at its version number, so a driver that reports no version is not treated as incompatible for that. If the interface is older, contradictory or can't be checked, a banner says so: tuning sliders and quick values, slot and tuning menu switching, applying presets, *Apply* and *Undo* are locked, while values can still be read and saved as a preset. Older drivers may number the tuning slots differently from the wheelbase, so Understeer shows no tuning slot then. Functions that don't use the tuning interface, such as the display test, keep their own checks.

The firmware version of the wheelbase needs hid-fanatecff 0.2.3 or newer. The steering wheel, its firmware and its LEDs need the current `master` of hid-fanatecff (October 2026 or newer); there is no numbered release with them yet. What a driver doesn't offer is left out.

## Tested hardware

Understeer is developed and tested with a CSL DD and a Podium Steering Wheel GT (firmware 8). Earlier testing used wheelbase firmware 1537. The real-hardware tests for 2.4.0 used firmware 2305 with hid-fanatecff 0.3.2 and covered reading, switching slots and the tuning menu, undo, and saving and applying presets, not every function. Other Fanatec hardware should work as far as hid-fanatecff supports it, but hasn't been tried by me.

## Values lost while writing

hid-fanatecff 0.3.2 can lose a value when several are written right after each other, as for a preset: a report of the wheelbase that comes in meanwhile replaces the values the driver just took. Understeer up to 2.5.0-beta.1 wrote them without a pause. On my CSL DD, one or two of the 16 values of a preset often kept their old value then.

From 2.5.0-beta.2, Understeer waits 20 ms between two values, so a whole preset takes about a third of a second. In my measurements 5 ms were enough, but I could only test with a CSL DD. If Understeer tells you that values were read back otherwise, please [report it](user-guide.md#reporting-problems): the report names these values, your wheelbase and the driver.

## Updating the driver

From 2.4.0, changing tuning values, slots and the tuning menu needs the tuning interface that hid-fanatecff introduced with 0.3.0, or a newer one compatible with it. Tested with real hardware: hid-fanatecff 0.3.2 with a CSL DD. Understeer checks the interface itself: some installations report no version number at all, and that alone doesn't make a driver incompatible.

Understeer never installs or updates the driver. To update it yourself:

1. Note the names of your tuning slots and [back up your Understeer data](updating.md#back-up-your-data).
2. Update the driver the way you installed it: through your distribution's package, or from source with DKMS or `make install`. Follow the [driver's instructions](https://github.com/gotzl/hid-fanatecff#installation) and those of your distribution; there is no single way for all of them. The `install.sh` of 0.3.2 doesn't replace a version already installed with DKMS (it stops and says so): remove the old one first.
3. Restart the computer (or reload the driver as its instructions say) and connect the wheelbase again.
4. Check what you have now:
   - **Interface:** Understeer no longer shows a banner about the tuning interface of the driver. That only means the interface fits, not that you have write access or that every function of the hardware works.
   - **Access rights:** Understeer shows no banner about write access. Otherwise see [Hardware Permissions](#hardware-permissions).
   - **Slot names:** older drivers may number the tuning slots differently from the wheelbase, so a name you gave a slot may now sit on another one.

## Hardware permissions

Understeer writes changes to the wheelbase as soon as you let go of a control, which needs write access to the device. Understeer uses only the permissions of the `hid-fanatecff` driver: it installs no udev rule of its own, changes no permissions and never asks for a password to write to the wheelbase. Without write access, changes are not written, and the app says so.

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

## Older Understeer rule

Older versions of Understeer installed their own udev rule (**Set Up**), or the README told you to: `/etc/udev/rules.d/99-fanatec-tuner.rules`. There were three versions of it. What they allow differs between the versions; all of them change access to the wheelbase beside the driver's rule, and none of them is needed any more. Understeer never changes or removes that file. Under *Preferences → Wheelbase* it tells you whether the file is one of the three versions, something else, or a file it can't check.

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
