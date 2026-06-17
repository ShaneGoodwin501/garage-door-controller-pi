# Pi hardening notes

A stock Raspbian install ships a lot of services you don't need on a
headless Pi. After install, I disabled the following to free ~50 MB of
RAM and shrink the attack surface. None of these are required for the
garage door controller to work.

```bash
sudo systemctl mask lightdm
sudo systemctl mask cups
sudo systemctl mask cups-browsed
sudo systemctl mask bluetooth
sudo systemctl mask ModemManager
sudo systemctl mask colord
sudo systemctl mask avahi-daemon
sudo systemctl mask rtkit-daemon
sudo systemctl mask triggerhappy
sudo systemctl mask packagekit
```

**Never** mask any of these on a WiFi-only Pi (e.g. the Zero W):

- `wpa_supplicant` — no ethernet fallback
- `NetworkManager` — manages the WiFi connection
- `networking.service` / `dhcpcd` — fallback network config
- `ssh` / `sshd` — your only way in
- `tailscaled` — if you use Tailscale for admin

If you ever accidentally disable `wpa_supplicant`, you'll need physical
access to the Pi: pull the SD card, mount `/dev/sdc2` on another
machine, and `rm /etc/systemd/system/wpa_supplicant.service` (the
mask symlink). Then reboot.
