#!/usr/bin/env python3
"""Make a copy of an OpenWrt settings backup with its secrets blanked.

    python3 blank_settings.py backup.tar.gz blanked.tar.gz [--keep etc/path ...]

The input is the archive made by "sysupgrade -b". Only the files listed in
ALLOWED are copied; everything else is left out and named on screen. Passwords,
keys, account names, network names and account hashes are replaced, and
comments in settings files are dropped. MAC addresses, IP addresses and host
names stay, so the copy is still private.
"""
import argparse
import base64
import fnmatch
import hashlib
import io
import re
import shlex
import sys
import tarfile

ALLOWED = (
    "etc/config/*",
    "etc/passwd",
    "etc/group",
    "etc/shadow",
    "etc/hosts",
    "etc/backup/installed_packages.txt",
    # sysupgrade writes this one itself: which services were switched off
    "etc/uci-defaults/10_disable_services",
)
# Never copied, even with --keep.
NEVER = ("etc/dropbear/*", "etc/uhttpd.key", "etc/uhttpd.crt", "*.pem", "*.key", "*.p12")

SECRET = re.compile(
    r"(^|_)(key[1-4]?|keys|password\d*|passwd|passphrase|pass|secret|token|psk|pin|apikey"
    r"|r0kh|r1kh|username|identity|email|account)$|(password|passphrase|secret|token|apikey)$"
)
# Names that are checked for in the finished copy. User names and network names
# are replaced too, but words like "admin" appear elsewhere for good reasons.
CHECKED = re.compile(r"(key[1-4]?|keys|password\d*|passwd|passphrase|pass|secret|token|psk|pin|r0kh|r1kh)$")
URL_LOGIN = re.compile(r"(\w+://)([^/@\s'\"]+)@")
URL_PARAM = re.compile(r"([?&;](?:key|apikey|token|password|passwd|pass|secret|auth|hash)=)([^&;\s'\"]+)", re.I)
PLACEHOLDER = "blanked-password"
NAME_PLACEHOLDER = "blanked-name"


def is_dummy(value):
    return value.startswith("blanked") or value.startswith("QkxBTktFR") or value == "$p$root"


def quote(value):
    return "'" + value.replace("'", "'\\''") + "'"


def dummy_wireguard_key(number):
    """A well-formed, made-up key, so that the interface can still come up."""
    return base64.b64encode(b"BLANKED" + hashlib.sha256(str(number).encode()).digest()[:25]).decode()


class Blanker:
    def __init__(self):
        self.secrets = set()
        self.ssids = {}
        self.keys = 0
        self.count = 0

    def value(self, config, name, value):
        if value == "" or is_dummy(value):
            return value
        low = name.lower()
        if config == "wireless" and low in ("ssid", "mesh_id"):
            self.count += 1
            return self.ssids.setdefault(value, "net-%d" % (len(self.ssids) + 1))
        if low in ("private_key", "public_key", "preshared_key"):
            self.keys += 1
            self.count += 1
            if low != "public_key":
                self.secrets.add(value)
            return dummy_wireguard_key(self.keys)
        if config == "rpcd":
            if low == "password":
                self.secrets.add(value)
                self.count += 1
                return "$p$root"
            if low == "username":
                return value
        # A path to a key file and the number of a WEP key slot are not secrets.
        if SECRET.search(low) and not value.startswith("/") and not (low == "key" and value in ("1", "2", "3", "4")):
            self.count += 1
            if CHECKED.search(low):
                self.secrets.add(value)
                return PLACEHOLDER
            return NAME_PLACEHOLDER
        for pattern in (URL_LOGIN, URL_PARAM):
            for found in pattern.finditer(value):
                self.secrets.add(found.group(2))
                self.count += 1
        value = URL_LOGIN.sub(r"\1blanked@", value)
        return URL_PARAM.sub(r"\1blanked", value)

    def config(self, config, text):
        """Read a settings file statement by statement and write it out again."""
        out, pending = [], ""
        for line in text.splitlines(keepends=True):
            if not pending and line.lstrip().startswith("#"):
                continue
            pending += line
            try:
                words = shlex.split(pending, comments=True)
            except ValueError:
                continue  # a quoted value that goes on to the next line
            pending = ""
            if not words:
                out.append("")
            elif words[0] in ("option", "list") and len(words) == 3:
                out.append("\t%s %s %s" % (words[0], words[1], quote(self.value(config, words[1], words[2]))))
            elif words[0] in ("config", "package") and len(words) in (2, 3):
                out.append(" ".join(words[:2] + [quote(w) for w in words[2:]]))
            else:
                raise ValueError("etc/config/%s has a line this tool does not understand" % config)
        if pending:
            raise ValueError("etc/config/%s has a quote that is never closed" % config)
        return "\n".join(out) + "\n"

    def shadow(self, text):
        lines = []
        for line in text.splitlines():
            part = line.split(":")
            if len(part) > 1 and len(part[1]) > 2:
                self.secrets.add(part[1])
                self.count += 1
                part[1] = "*"
            lines.append(":".join(part))
        return "\n".join(lines) + "\n"

    def file(self, name, data):
        if name == "etc/shadow":
            return self.shadow(data.decode()).encode()
        if name.startswith("etc/config/"):
            return self.config(name.rsplit("/", 1)[1], data.decode()).encode()
        return data


def clean_name(name):
    while name.startswith("./"):
        name = name[2:]
    if name.startswith("/") or ".." in name.split("/"):
        raise ValueError("the backup holds an unsafe path")
    return name


def matches(name, patterns):
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def blank_archive(source, target, keep=(), say=print):
    """Write the blanked copy of source to target. Raise ValueError if it cannot
    be vouched for; nothing is left at target in that case."""
    blanker = Blanker()
    files = []
    with tarfile.open(source) as old:
        for member in old.getmembers():
            name = clean_name(member.name)
            if member.isdir():
                continue
            wanted = matches(name, ALLOWED) or name in keep
            if not member.isfile() or not wanted or matches(name, NEVER) or name.endswith((".bak", "-opkg")):
                say("left out " + name)
                continue
            data = blanker.file(name, old.extractfile(member).read())
            if not matches(name, ALLOWED):
                say("copied AS IT IS, check it yourself: " + name)
            files.append((name, member.mode, data))
    whole = b"\0".join(data for _, _, data in files)
    left = [s for s in blanker.secrets if len(s) > 3 and not is_dummy(s) and s.encode() in whole]
    if left:
        raise ValueError("%d secrets are still in the copy; no copy was written" % len(left))
    with tarfile.open(target, "w:gz") as new:
        for name, mode, data in files:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            new.addfile(info, io.BytesIO(data))
    say("%d values blanked in %d files; no blanked password or key was found again in the copy"
        % (blanker.count, len(files)))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("backup")
    parser.add_argument("copy")
    parser.add_argument("--keep", action="append", default=[], help="also copy this file, unchanged")
    args = parser.parse_args()
    try:
        blank_archive(args.backup, args.copy, args.keep)
    except (ValueError, OSError, tarfile.TarError) as error:
        sys.exit("error: %s" % error)


if __name__ == "__main__":
    main()
