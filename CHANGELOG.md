# Changelog

What each version added, changed or mended, newest first. Versions are
`YY.MM.N`: the year, the month and a count within it.

## 26.12.1 - 2026-12-26

The first version.

- `rehearse.py` starts OpenWrt's own x86/64 image in QEMU with a copy of your
  router's settings, upgrades it one release at a time with `sysupgrade`, and
  writes a report of what changed and whether every interface and service that
  worked before still works.
- `blank_settings.py` makes that copy with the passwords, keys, account names and
  Wi-Fi names replaced.
- `example_backup.py` makes up a backup to try it with.
