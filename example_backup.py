#!/usr/bin/env python3
"""Write a made-up settings backup, to try the rehearsal without a router.

    python3 example_backup.py example-backup.tar.gz

Everything in it is invented: the addresses are from the ranges kept for
documentation, the MAC addresses likewise, and the passwords are words.
"""
import io
import sys
import tarfile

FILES = {
    "etc/config/system": """
config system
\toption hostname 'example-router'
\toption timezone 'UTC'
\toption ttylogin '0'

config timeserver 'ntp'
\toption enabled '1'
\tlist server '0.openwrt.pool.ntp.org'
""",
    "etc/config/network": """
config interface 'loopback'
\toption device 'lo'
\toption proto 'static'
\toption ipaddr '127.0.0.1'
\toption netmask '255.0.0.0'

config device
\toption name 'br-lan'
\toption type 'bridge'
\tlist ports 'lan1'
\tlist ports 'lan2'
\tlist ports 'lan3'
\tlist ports 'lan4'

config interface 'lan'
\toption device 'br-lan'
\toption proto 'static'
\toption ipaddr '192.0.2.1'
\toption netmask '255.255.255.0'

config interface 'wan'
\toption device 'wan'
\toption proto 'pppoe'
\toption username 'madeup-user@example.com'
\toption password 'made-up-pppoe-pass'
""",
    "etc/config/dhcp": """
config dnsmasq
\toption domainneeded '1'
\toption localise_queries '1'
\toption local '/lan/'
\toption domain 'lan'
\toption authoritative '1'

config dhcp 'lan'
\toption interface 'lan'
\toption start '100'
\toption limit '100'
\toption leasetime '12h'

config dhcp 'wan'
\toption interface 'wan'
\toption ignore '1'

config host
\toption name 'example-server'
\toption mac '00:00:5E:00:53:10'
\toption ip '192.0.2.10'
""",
    "etc/config/firewall": """
config defaults
\toption input 'REJECT'
\toption output 'ACCEPT'
\toption forward 'REJECT'
\toption synflood_protect '1'

config zone
\toption name 'lan'
\tlist network 'lan'
\toption input 'ACCEPT'
\toption output 'ACCEPT'
\toption forward 'ACCEPT'

config zone
\toption name 'wan'
\tlist network 'wan'
\toption input 'REJECT'
\toption output 'ACCEPT'
\toption forward 'REJECT'
\toption masq '1'
\toption mtu_fix '1'

config forwarding
\toption src 'lan'
\toption dest 'wan'

config redirect
\toption name 'example-vpn'
\toption target 'DNAT'
\toption src 'wan'
\toption dest 'lan'
\toption proto 'udp'
\toption src_dport '51820'
\toption dest_ip '192.0.2.10'
\toption dest_port '51820'
""",
    "etc/config/wireless": """
config wifi-device 'radio0'
\toption type 'mac80211'
\toption path 'platform/example/wifi0'
\toption band '5g'
\toption channel '36'

config wifi-iface 'default_radio0'
\toption device 'radio0'
\toption network 'lan'
\toption mode 'ap'
\toption ssid 'Made Up Home Net'
\toption encryption 'sae-mixed'
\toption key 'made-up-wifi-pass'
""",
    "etc/shadow": "root:$1$madeup$shadowhashshadow:19000:0:99999:7:::\n"
                  "daemon:*:0:0:99999:7:::\nnobody:*:0:0:99999:7:::\n",
    "etc/backup/installed_packages.txt": "tcpdump\toverlay\nbase-files\trom\n",
}


def write(path):
    with tarfile.open(path, "w:gz") as archive:
        for name, text in sorted(FILES.items()):
            data = text.lstrip("\n").encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o600
            archive.addfile(info, io.BytesIO(data))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    write(sys.argv[1])
    print("wrote " + sys.argv[1])
