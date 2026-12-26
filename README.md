# openwrt-rehearsal

Try an OpenWrt upgrade on an emulated router that has your settings, before you
try it on the real one.

**Status: new.** It has run from start to finish with the made-up backup that
`example_backup.py` writes, from 24.10.5 over 24.10.8 to 25.12.7 on Ubuntu 24.04
with QEMU, and wrote its report. It has not been run with a real router's backup,
and on no other system. The blanking has its test. If you try it with your own
settings, an issue that says how it went helps, without the settings.

## What it does

1. Takes a settings backup of your router and makes a copy with the passwords
   and keys blanked.
2. Downloads OpenWrt's own x86/64 images from downloads.openwrt.org and checks
   each against the `sha256sums` file OpenWrt publishes beside it.
3. Starts the release you run now in QEMU and restores the blanked settings.
4. Upgrades it with `sysupgrade`, one release at a time.
5. After each step writes what changed: packages, interfaces, addresses, routes,
   firewall, wireless and DHCP settings, services, and a verdict.

It never contacts your router. You give it a file. The emulated router's network
cards are cut off from your computer and your network. The only network use is
your computer downloading the images.

## What it needs

- Linux, Python 3 and `qemu-system-x86_64`. No other Python packages.
- KVM makes it much faster; without it QEMU emulates in software.
- About 2 GB of free disk space.
- OpenWrt releases 22.03 or later (the firewall is read with `nft`).

## How to run it

Make the backup on your router and copy it to your computer. `-k` also records
which packages you added:

```sh
ssh root@192.0.2.1 'sysupgrade -k -b /tmp/backup.tar.gz'
scp -O root@192.0.2.1:/tmp/backup.tar.gz .
```

Use your router's address. Then:

```sh
python3 rehearse.py --backup backup.tar.gz --from 24.10.5 --to 24.10.8 25.12.7
```

To make only the blanked copy:

```sh
python3 blank_settings.py backup.tar.gz blanked.tar.gz
python3 test_blank_settings.py     # proves the blanking on made-up settings
```

The blanked copy can itself be given to `--backup`.

Your router's port names (`lan1`, `wan`) become emulated cards (`eth0`,
`eth1`). The report lists the mapping; `--port lan3=eth4` changes one.

## Reading the result

`rehearsal/report.md` starts with the overall verdict.

| Verdict | Meaning |
|---|---|
| OK | Nothing that was compared is different. |
| CHECK | Something changed. Read the lines; many changes are normal. |
| FAIL | The router did not come back on the new release, or an interface or service that worked before the step does not work after it. |
| DID NOT FINISH | The rehearsal itself broke off. It says nothing about your upgrade. |

Read "Interfaces up before any upgrade" first. An interface that could not come
up in the emulator at all (PPPoE, a modem, a VPN whose package is missing) is
not tested by any later step.

Beside the report: the router's state at each stage, `console.log`, and
`blanked-settings.tar.gz`.

## What it cannot prove

- Anything about your device's flash, boot loader, partition layout or whether
  its own image installs. The emulator uses the x86/64 image.
- Wi-Fi. There are no radios. Wireless settings are compared as text only.
- Switch and VLAN hardware behavior.
- Packages you added. A plain `sysupgrade` does not keep them and this tool
  installs none, so their settings are never exercised. The report lists them if
  the backup was made with `-k`.
- Packages that do not exist for x86, and device-specific drivers.
- Whether traffic gets through. No traffic is sent.
- That your settings are converted the same way on your device; some
  conversions can depend on the hardware.

An OK result lowers the risk. It does not replace a backup and a way to recover
your router.

## What is blanked, and what is not

Only these files are copied: `etc/config/*`, `etc/passwd`, `etc/group`,
`etc/shadow`, `etc/hosts`, the package list and the list of switched-off
services. Everything else, SSH keys and certificates included, is left out and
named on screen. `--keep PATH`, on either script, copies one more file
**unchanged**; check it yourself.

Passwords, keys, account names and Wi-Fi network names in the settings files are
replaced, as are account hashes and comments. A secret stored under an unusual
option name, or inside a command line in a setting, can be missed.

**Do not publish the copy or the results.** MAC addresses, IP addresses, host
names and firewall rules are still in them.
