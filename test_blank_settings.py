#!/usr/bin/env python3
"""Blank a made-up settings backup and check that each kind of secret is gone."""
import base64
import io
import os
import tarfile
import tempfile
import unittest

import blank_settings

def made_up_key(which):
    """Shaped like a WireGuard key, built here so that no file holds one."""
    return base64.b64encode(("made-up-%s" % which).ljust(32, "-").encode()).decode()


# Every value that must not survive, by kind. All made up.
SECRETS = {
    "Wi-Fi password": "made-up-wifi-pass",
    "Wi-Fi password with a quote": "made'up quoted pass",
    "WPA3 password": "made-up-sae-pass",
    "Wi-Fi network name": "Made Up Home Net",
    "RADIUS secret": "made-up-radius-secret",
    "enterprise identity": "madeup-identity",
    "roaming key": "00:00:5e:00:53:01,ap.example.com,0123456789abcdef0123456789abcdef",
    "PPPoE user": "madeup-user@example.com",
    "PPPoE password": "made-up-pppoe-pass",
    "WireGuard private key": made_up_key("private"),
    "WireGuard peer key": made_up_key("peer"),
    "WireGuard shared key": made_up_key("shared"),
    "DDNS password": "made-up-ddns-pass",
    "token in a URL": "madeupurltoken123",
    "login in a URL": "madeupname:madeupurlpass",
    "web account password hash": "$1$madeup$rpcdhashrpcdhash",
    "root password hash": "$1$madeup$shadowhashshadow",
    "VPN password": "made-up-openvpn-pass",
    "password in a comment": "made-up-old-comment-pass",
    "password in a script": "made-up-script-pass",
    "SSH host key": "made-up-host-key-bytes",
    "certificate key": "made-up-certificate-key",
}


def q(kind):
    return blank_settings.quote(SECRETS[kind])


def settings():
    return {
        "etc/config/wireless": f"""
config wifi-iface 'a'
\toption ssid {q('Wi-Fi network name')}
\toption key {q('Wi-Fi password')}
\t# option key '{SECRETS['password in a comment']}'
config wifi-iface 'b'
\toption ssid {q('Wi-Fi network name')}
\toption key {q('Wi-Fi password with a quote')}
\toption sae_password {q('WPA3 password')}
\toption auth_secret {q('RADIUS secret')}
\toption identity {q('enterprise identity')}
\tlist r0kh {q('roaming key')}
""",
        "etc/config/network": f"""
config interface 'wan'
\toption proto 'pppoe'
\toption username {q('PPPoE user')}
\toption password "{SECRETS['PPPoE password']}"
config interface 'vpn'
\toption private_key {q('WireGuard private key')}
config wireguard_vpn
\toption public_key {q('WireGuard peer key')}
\toption preshared_key {q('WireGuard shared key')}
\toption persistent_keepalive '25'
""",
        "etc/config/ddns": f"""
config service 'a'
\toption password {q('DDNS password')}
\toption update_url 'https://{SECRETS['login in a URL']}@example.com/update?token={SECRETS['token in a URL']}'
""",
        "etc/config/openvpn": f"config openvpn 'c'\n\toption askpass_secret {q('VPN password')}\n",
        "etc/config/uhttpd": "config uhttpd 'main'\n\toption key '/etc/uhttpd.key'\n",
        "etc/config/rpcd": f"config login\n\toption username 'root'\n\toption password {q('web account password hash')}\n",
        "etc/shadow": f"root:{SECRETS['root password hash']}:0:0:99999:7:::\ndaemon:*:0:0:99999:7:::\n",
        "etc/rc.local": f"login -p {SECRETS['password in a script']}\n",
        "etc/dropbear/dropbear_ed25519_host_key": SECRETS["SSH host key"],
        "etc/uhttpd.key": SECRETS["certificate key"],
    }


def pack(path, files):
    with tarfile.open(path, "w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def unpack(path):
    with tarfile.open(path) as tar:
        return {m.name: tar.extractfile(m).read().decode() for m in tar.getmembers()}


class BlankingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.backup = os.path.join(folder.name, "backup.tar.gz")
        self.copy = os.path.join(folder.name, "blanked.tar.gz")
        self.again = os.path.join(folder.name, "again.tar.gz")
        pack(self.backup, settings())
        blank_settings.blank_archive(self.backup, self.copy, say=lambda line: None)
        self.files = unpack(self.copy)

    def test_no_secret_is_left(self):
        whole = "\n".join(self.files.values())
        for kind, value in SECRETS.items():
            with self.subTest(kind):
                self.assertNotIn(value, whole)
                self.assertNotIn(value.replace("'", "'\\''"), whole)

    def test_other_settings_survive(self):
        self.assertIn("option persistent_keepalive '25'", self.files["etc/config/network"])
        self.assertIn("option key '/etc/uhttpd.key'", self.files["etc/config/uhttpd"])
        self.assertIn("option username 'root'", self.files["etc/config/rpcd"])
        self.assertEqual(self.files["etc/config/wireless"].count("'net-1'"), 2)

    def test_blanking_twice_changes_nothing(self):
        blank_settings.blank_archive(self.copy, self.again, say=lambda line: None)
        self.assertEqual(unpack(self.again), self.files)

    def test_a_secret_that_stays_stops_the_copy(self):
        pack(self.backup, {"etc/config/a": "config a\n\toption password 'made-up-repeat'\n\toption note 'made-up-repeat'\n"})
        os.remove(self.copy)
        with self.assertRaises(ValueError):
            blank_settings.blank_archive(self.backup, self.copy, say=lambda line: None)
        self.assertFalse(os.path.exists(self.copy))


if __name__ == "__main__":
    unittest.main()
