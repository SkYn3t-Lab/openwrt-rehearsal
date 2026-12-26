#!/usr/bin/env python3
"""Rehearse an OpenWrt upgrade on an emulated router that has your settings.

    python3 rehearse.py --backup backup.tar.gz --from 24.10.5 --to 24.10.8 25.12.7

The emulated router runs OpenWrt's x86/64 image in QEMU. It is driven over its
serial console, gets its files on a second virtual disk, and every one of its
network cards is cut off from your computer and your network.
"""
import argparse
import difflib
import hashlib
import io
import json
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zlib

import blank_settings

SITE = "https://downloads.openwrt.org/releases/%s/targets/x86/64/"
IMAGE = "openwrt-%s-x86-64-generic-ext4-combined.img.gz"
VERSION = re.compile(r"^\d+\.\d+\.\d+(-rc\d+)?$")
READY = b"Please press Enter to activate this console"
PORT = re.compile(r"^(lan\d*|wan\d?|eth\d+)$")
# The settings lines that name a network port, as blank_settings writes them.
PORT_LINES = {
    "etc/config/network": re.compile(r"^(\t(?:option (?:device|ports|ifname|name)|list (?:ports|ifname)) ')(.*)'$", re.M),
    "etc/config/system": re.compile(r"^(\toption dev ')(.*)'$", re.M),
}
STATE = r"""echo '## uci'; uci show
echo '## packages'; { opkg list-installed || apk list -I; } 2>/dev/null
echo '## interfaces'; ubus call network.interface dump
echo '## addresses'; ip -4 -o addr show | awk '{print $2, $4}'
echo '## routes'; ip -4 route show
echo '## firewall'; nft list ruleset | sed 's/packets [0-9]* bytes [0-9]*//'
echo '## enabled'; for s in /etc/init.d/*; do "$s" enabled >/dev/null 2>&1 && echo "${s##*/}"; done
echo '## running'; for s in /etc/init.d/*; do "$s" running >/dev/null 2>&1 && echo "${s##*/}"; done
echo '## end'
"""


class CannotRun(Exception):
    pass


def say(line):
    print(line, flush=True)


# ---- images ---------------------------------------------------------------

def download(url):
    try:
        with urllib.request.urlopen(url, timeout=120) as answer:
            return answer.read()
    except OSError as error:
        raise CannotRun("could not download %s: %s" % (url, error))


def image(version, cache):
    """Return the path of OpenWrt's image for version, checked against the
    sha256sums file OpenWrt publishes beside it."""
    name = IMAGE % version
    sums = download(SITE % version + "sha256sums").decode()
    wanted = [line.split()[0] for line in sums.splitlines() if line.split()[1:] == ["*" + name]]
    if len(wanted) != 1:
        raise CannotRun("%s is not listed in OpenWrt's sha256sums for %s" % (name, version))
    path = os.path.join(cache, name)
    if os.path.exists(path):
        with open(path, "rb") as kept:
            if hashlib.sha256(kept.read()).hexdigest() == wanted[0]:
                return path
    say("downloading " + name)
    data = download(SITE % version + name)
    if hashlib.sha256(data).hexdigest() != wanted[0]:
        raise CannotRun("%s is not what OpenWrt published" % name)
    with open(path, "wb") as kept:
        kept.write(data)
    return path


def boot_disk(packed, path):
    with open(packed, "rb") as source:
        # The image carries extra data after the compressed stream, which the
        # gzip module refuses; zlib stops where the stream ends.
        data = zlib.decompressobj(wbits=31).decompress(source.read())
    with open(path, "wb") as disk:
        disk.write(data)
        disk.truncate(max(len(data), 1 << 30))  # room for a larger layout


# ---- the settings ---------------------------------------------------------

def port_names(files):
    found = []
    for name, pattern in PORT_LINES.items():
        for _, value in pattern.findall(files.get(name, "")):
            for word in value.split():
                port = re.split(r"[.:]", word)[0]
                if PORT.match(port) and port not in found:
                    found.append(port)
    return found


def port_map(ports, chosen):
    """Give each of the device's ports the name of an emulated network card."""
    result = dict(chosen)
    result.update({p: p for p in ports if p.startswith("eth") and p not in result})
    order = sorted(ports, key=lambda p: (p.startswith("wan"), p))
    if "wan" in ports and "wan" not in result and "eth1" not in result.values():
        result["wan"] = "eth1"
    free = ("eth%d" % n for n in range(64))
    for port in order:
        if port not in result:
            result[port] = next(c for c in free if c not in result.values())
    return result


def for_emulation(blanked, adapted, chosen):
    """Copy the blanked settings, renaming ports and leaving the console open.
    Return the port map and the packages the backup says were added."""
    with tarfile.open(blanked) as old:
        members = [(m, old.extractfile(m).read()) for m in old.getmembers() if m.isfile()]
    texts = {m.name: d.decode() for m, d in members if m.name in PORT_LINES}
    mapping = port_map(port_names(texts), chosen)

    def rename(match):
        words = []
        for word in match.group(2).split():
            port = re.split(r"[.:]", word)[0]
            words.append(mapping.get(port, port) + word[len(port):])
        return match.group(1) + " ".join(words) + "'"

    added = []
    with tarfile.open(adapted, "w:gz") as new:
        for member, data in members:
            if member.name in PORT_LINES:
                text = PORT_LINES[member.name].sub(rename, data.decode())
                text = text.replace("option ttylogin '1'", "option ttylogin '0'")
                data = text.encode()
            if member.name == "etc/backup/installed_packages.txt":
                added = [line.split("\t")[0] for line in data.decode().splitlines() if line.endswith("\toverlay")]
            member.size = len(data)
            new.addfile(member, io.BytesIO(data))
    return mapping, added


# ---- the emulated router --------------------------------------------------

class Router:
    def __init__(self, folder, disk, payload, cards, memory, log):
        self.log = open(log, "wb")
        self.errors = open(os.path.join(folder, "qemu.log"), "w+b")
        address = os.path.join(folder, "serial")
        command = [
            "qemu-system-x86_64", "-accel", "kvm", "-accel", "tcg", "-m", str(memory), "-smp", "2",
            "-display", "none", "-monitor", "none", "-serial", "unix:%s,server=on,wait=off" % address,
            "-drive", "file=%s,format=raw,if=virtio" % disk,
            "-drive", "file=%s,format=raw,if=virtio,readonly=on" % payload,
        ]
        for n in range(cards):
            # restrict=on: the card reaches neither this computer nor anything beyond.
            command += ["-netdev", "user,id=n%d,restrict=on" % n, "-device", "virtio-net-pci,netdev=n%d" % n]
        self.machine = subprocess.Popen(command, stdout=self.errors, stderr=self.errors)
        self.serial = socket.socket(socket.AF_UNIX)
        self.number = 0
        for _ in range(100):
            try:
                self.serial.connect(address)
                return
            except OSError:
                time.sleep(0.2)
        self.stop()
        raise CannotRun("QEMU did not start: " + self.errors_text())

    def errors_text(self):
        with open(self.errors.name, "rb") as log:
            return log.read().decode(errors="replace")[-2000:]

    def send(self, text):
        self.serial.sendall(text.encode())

    def run(self, command, wait=60):
        """Run a command on the console. Return (exit code, output), or None
        if it did not finish in time."""
        if self.machine.poll() is not None:
            raise CannotRun("QEMU stopped: " + self.errors_text())
        self.number += 1
        n = self.number
        # The quotes keep the echo of the typed line from looking like the answer.
        self.send("echo @@'B'%d; { %s; } 2>&1; echo @@'E'%d $?\n" % (n, command, n))
        answer = re.compile(rb"@@B%d\r*\n(.*?)@@E%d (\d+)" % (n, n), re.S)
        seen, until = b"", time.monotonic() + wait
        while time.monotonic() < until:
            if not select.select([self.serial], [], [], 1)[0]:
                continue
            got = self.serial.recv(65536)
            if not got:
                raise CannotRun("the console closed: " + self.errors_text())
            self.log.write(got)
            self.log.flush()
            seen += got
            found = answer.search(seen)
            if found:
                return int(found.group(2)), found.group(1).decode(errors="replace").replace("\r", "")
        return None

    def must(self, command, wait=60):
        result = self.run(command, wait)
        if result is None or result[0] != 0:
            raise CannotRun("this failed on the emulated router: %s\n%s" % (command, result[1] if result else "no answer"))
        return result[1]

    def version(self):
        result = self.run("cat /etc/openwrt_release; test ! -e /tmp/rehearsal.mark", wait=5)
        if result is None or result[0] != 0:
            return None
        found = re.search(r"^DISTRIB_RELEASE='(.*)'", result[1], re.M)
        return found.group(1) if found else None

    def quiet_until(self, marker, wait):
        """Read the console without typing until marker shows. Anything typed
        while the boot menu is up would be taken as that menu's keys."""
        seen, until = b"", time.monotonic() + wait
        while time.monotonic() < until:
            if self.machine.poll() is not None:
                raise CannotRun("QEMU stopped: " + self.errors_text())
            if not select.select([self.serial], [], [], 1)[0]:
                continue
            got = self.serial.recv(65536)
            if not got:
                raise CannotRun("the console closed: " + self.errors_text())
            self.log.write(got)
            self.log.flush()
            seen = (seen + got)[-4096:]
            if marker in seen:
                return True
        return False

    def wait_for(self, version, wait, settle):
        """Wait for a freshly booted router that runs version."""
        until = time.monotonic() + wait
        # OpenWrt says this on its console once it has started.
        if not self.quiet_until(READY, wait):
            return False
        while time.monotonic() < until:
            self.send("\n")
            if self.version() == version:
                time.sleep(settle)
                self.send("\n")
                self.run("dmesg -n 1")  # keep kernel messages out of the answers
                return True
            time.sleep(5)
        return False

    def stop(self):
        self.machine.kill()
        self.machine.wait(timeout=30)
        self.log.close()


# ---- what changed ---------------------------------------------------------

def package_versions(lines):
    result = {}
    for line in lines:
        found = re.match(r"^(\S+) - (\S+)", line) or re.match(r"^(\S+?)-(\d[^\s-]*(?:-r\d+)?)\s", line)
        if found:
            result[found.group(1)] = found.group(2)
    return result


def sections(text):
    parts, name = {}, None
    for line in text.splitlines():
        if line.startswith("## "):
            name = line[3:]
            parts[name] = []
        elif name and line.strip():
            parts[name].append(line)
    if "end" not in parts:
        raise CannotRun("the router's state was read incompletely")
    state = {k: parts.get(k, []) for k in ("addresses", "routes", "firewall", "enabled", "running")}
    for package in ("network", "wireless", "dhcp", "firewall", "other"):
        state[package + " settings"] = []
    for line in parts.get("uci", []):
        package = line.split(".", 1)[0]
        if package in ("ucitrack", "luci"):
            continue
        key = package if package in ("network", "wireless", "dhcp", "firewall") else "other"
        state[key + " settings"].append(line)
    try:
        dump = json.loads("\n".join(parts.get("interfaces", [])))
    except ValueError:
        raise CannotRun("the list of interfaces was not readable")
    state["interfaces up"] = sorted(i["interface"] for i in dump.get("interface", []) if i.get("up"))
    state["packages"] = package_versions(parts.get("packages", []))
    return state


def compare(before, after):
    """Return (verdict, lines of the report) for one upgrade step."""
    bad, look, out = [], [], []
    for name, label in (("interfaces up", "interfaces no longer up"), ("running", "services no longer running")):
        gone = sorted(set(before[name]) - set(after[name]))
        if gone:
            bad.append("%s: %s" % (label, ", ".join(gone)))
    old, new = before["packages"], after["packages"]
    gone, came = sorted(set(old) - set(new)), sorted(set(new) - set(old))
    changed = sum(1 for p in set(old) & set(new) if old[p] != new[p])
    out += ["", "## packages", "", "removed: " + (", ".join(gone) or "none"),
            "added: " + (", ".join(came) or "none"), "new version of the same package: %d" % changed]
    if gone:
        look.append("%d packages are gone" % len(gone))
    for name in before:
        if name == "packages":
            continue
        diff = [line for line in difflib.unified_diff(before[name], after[name], lineterm="", n=0)][2:]
        diff = [line for line in diff if not line.startswith("@@")]
        out += ["", "## " + name, ""]
        out += ["```diff"] + diff + ["```"] if diff else ["no change"]
        if diff:
            look.append(name + " changed")
    verdict = "FAIL" if bad else "CHECK" if look else "OK"
    reasons = bad + look or ["nothing that was compared is different"]
    return verdict, ["verdict: **%s**" % verdict, ""] + ["- " + r for r in reasons] + out


# ---- the rehearsal --------------------------------------------------------

def rehearse(args):
    versions = [args.version_from] + args.to
    for version in versions:
        if not VERSION.match(version):
            raise CannotRun("%r is not a release number such as 24.10.5" % version)
    if not shutil.which("qemu-system-x86_64"):
        raise CannotRun("qemu-system-x86_64 is not installed")
    chosen = dict(pair.split("=", 1) for pair in args.port)
    os.umask(0o077)
    out, cache = args.out, args.cache
    os.makedirs(out, exist_ok=True)
    os.makedirs(cache, exist_ok=True)

    blanked = os.path.join(out, "blanked-settings.tar.gz")
    blank_settings.blank_archive(args.backup, blanked, args.keep, say=say)
    images = {v: image(v, cache) for v in versions}

    report = ["# Upgrade rehearsal: " + " -> ".join(versions), ""]
    worst, done = "OK", False
    with tempfile.TemporaryDirectory() as folder:
        adapted = os.path.join(folder, "settings.tar.gz")
        mapping, added = for_emulation(blanked, adapted, chosen)
        report.append("ports, device = emulated: " + (", ".join("%s = %s" % p for p in sorted(mapping.items())) or "none named"))
        script = os.path.join(folder, "state.sh")
        with open(script, "w") as handle:
            handle.write(STATE)
        payload = os.path.join(folder, "payload.tar")
        with tarfile.open(payload, "w", format=tarfile.GNU_FORMAT) as tar:
            tar.add(adapted, "settings.tar.gz")
            tar.add(script, "state.sh")
            for version in args.to:
                tar.add(images[version], version + ".img.gz")
        disk = os.path.join(folder, "disk.img")
        boot_disk(images[args.version_from], disk)
        cards = [int(c[3:]) + 1 for c in mapping.values() if re.match(r"^eth\d+$", c)]
        cards = max(cards + [2])
        if cards > 16:
            raise CannotRun("more network ports than this tool can emulate")

        router = Router(folder, disk, payload, cards, args.memory, os.path.join(out, "console.log"))
        try:
            def unpack(name):
                router.must("mkdir -p /tmp/rehearsal && tar -xf /dev/vdb -C /tmp/rehearsal " + name, wait=300)

            def state(number, version):
                unpack("state.sh")
                text = router.must("sh /tmp/rehearsal/state.sh", wait=300)
                with open(os.path.join(out, "%d-%s.txt" % (number, version)), "w") as handle:
                    handle.write(text)
                return sections(text)

            say("starting OpenWrt " + args.version_from)
            if not router.wait_for(args.version_from, args.boot_wait, 20):
                raise CannotRun("the emulated router did not come up; see console.log")
            say("restoring the blanked settings")
            unpack("settings.tar.gz")
            router.must("sysupgrade -r /tmp/rehearsal/settings.tar.gz && sync", wait=120)
            router.run("touch /tmp/rehearsal.mark; reboot", wait=10)
            if not router.wait_for(args.version_from, args.boot_wait, args.settle):
                raise CannotRun("the router did not come back with your settings; see console.log")
            before = state(0, args.version_from)
            report += ["", "Interfaces up before any upgrade: " + (", ".join(before["interfaces up"]) or "none")]
            missing = sorted(set(added) - set(before["packages"]))
            if missing:
                report += ["", "**Added to your router and NOT rehearsed** (not installed here): " + ", ".join(missing)]

            old = args.version_from
            for number, version in enumerate(args.to, 1):
                say("upgrading %s -> %s" % (old, version))
                unpack(version + ".img.gz")
                router.run("touch /tmp/rehearsal.mark", wait=10)
                router.send("sysupgrade -v /tmp/rehearsal/%s.img.gz\n" % version)
                time.sleep(20)
                if not router.wait_for(version, args.boot_wait, args.settle):
                    report += ["", "# %s -> %s" % (old, version), "",
                               "verdict: **FAIL** (the router did not come back running %s; see console.log)" % version]
                    worst = "FAIL"
                    break
                after = state(number, version)
                verdict, lines = compare(before, after)
                say("  " + verdict)
                report += ["", "# %s -> %s" % (old, version), ""] + lines
                worst = max(worst, verdict, key=("OK", "CHECK", "FAIL").index)
                before, old = after, version
            done = True
        finally:
            router.stop()
            report.insert(2, "overall: **%s**\n" % (worst if done else "DID NOT FINISH"))
            with open(os.path.join(out, "report.md"), "w") as handle:
                handle.write("\n".join(report) + "\n")
    say("%s - the report is %s" % (worst, os.path.join(out, "report.md")))
    return 1 if worst == "FAIL" else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--backup", required=True, help='the file "sysupgrade -b" made')
    parser.add_argument("--from", dest="version_from", required=True, help="the release your router runs now")
    parser.add_argument("--to", nargs="+", required=True, help="the releases to step through, in order")
    parser.add_argument("--out", default="rehearsal", help="folder for the results")
    parser.add_argument("--cache", default=os.path.expanduser("~/.cache/openwrt-rehearsal"), help="folder for images")
    parser.add_argument("--port", action="append", default=[], metavar="NAME=ethN", help="choose a port's emulated card")
    parser.add_argument("--keep", action="append", default=[], help="also copy this file of the backup, unchanged")
    parser.add_argument("--memory", type=int, default=1024, help="MiB for the emulated router")
    parser.add_argument("--boot-wait", type=int, default=900, help="seconds to wait for a boot or an upgrade")
    parser.add_argument("--settle", type=int, default=60, help="seconds to let services start after a boot")
    try:
        return rehearse(parser.parse_args())
    except (CannotRun, ValueError, OSError, tarfile.TarError) as error:
        say("cannot run: %s" % error)
        return 2


if __name__ == "__main__":
    sys.exit(main())
