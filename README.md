# Garage Door Controller — Raspberry Pi

A self-hosted, internet-accessible garage door controller. Tap a button on
your phone from anywhere in the world, and a relay on the Pi clicks the
garage door opener for one second.

Built around:

- **Raspberry Pi** (tested on a Pi Zero W with Raspbian 12 / kernel 6.12)
- **5V active-low relay module** on **GPIO 18 (BCM)**
- **Flask + Waitress** Python web app
- **lighttpd** for TLS termination and reverse proxy
- **Let's Encrypt** for a real, auto-renewing HTTPS certificate
- **Tailscale** (optional) for admin access without exposing the Pi

The end result looks like this:

```
┌─────────────────────────────────────┐
│            GARAGE DOOR              │
│                                     │
│              ╭───────╮              │
│             │  PRESS  │  ← 200×200px blue circle,   │
│              ╰───────╯    turns red while held      │
│                                     │
│        Last opened: 12s ago         │
└─────────────────────────────────────┘
```

---

## Hardware

| Component | Notes |
|-----------|-------|
| Raspberry Pi Zero W | WiFi-only. Anything Pi 3/4/5 also works. |
| 5V relay module (1 channel) | Active-low input. **VCC → Pi 5V, GND → Pi GND, IN → GPIO 18.** |
| Jumper wires | Female-to-female Dupont typically. |
| MicroSD card (8 GB+) | Raspbian Lite (no desktop — saves ~250 MB RAM). |
| 5V / 2.5A micro-USB supply | The Pi Zero W's WiFi is fussy about under-voltage. |

### Wiring (active-low relay)

```
   Relay module             Pi header
  ┌──────────┐            ┌──────────┐
  │   VCC  ●─┼────────────┼─●  5V    │  pin 2 or 4
  │   GND  ●─┼────────────┼─●  GND   │  pin 6, 9, 14, 20, 25, 30, 34, 39
  │    IN  ●─┼────────────┼─●  GPIO18│  pin 12
  └──────────┘            └──────────┘
```

The relay is **active-low**: pull GPIO 18 to `LOW` to energise the relay
(closing the contact on the dry side), and back to `HIGH` to release. This
matches the convention of virtually all cheap "Arduino relay" modules and
means the door stays put if the Pi crashes mid-trigger.

> ⚠️ **High-voltage warning.** If the relay is switching mains (110/240 V),
> wire the dry-contact side with the breaker OFF, and consider an
> electrician. Many garage door openers use a low-voltage push-button
> input — check yours before going near mains.

### How the relay pulses the door

The web app's `activate_relay()` function:

1. Sets GPIO 18 `LOW` (relay energised, contact closed).
2. Waits **1 second**.
3. Sets GPIO 18 `HIGH` (relay released, contact open).

That 1-second pulse mimics a finger pushing the wall button once — enough
to trigger virtually any opener's "press to toggle" logic.

---

## Software stack

| Layer | What it does | Why this choice |
|-------|--------------|-----------------|
| **Flask** | Serves the login + control pages and the `/trigger` POST endpoint. | Tiny, well-known, plays nicely with RPi.GPIO. |
| **Waitress** | WSGI server bound to `127.0.0.1:6798`. | Pure-Python, no gunicorn/nginx-sidecar complexity, light on the Zero. |
| **lighttpd** | Terminates TLS on `:443`, reverse-proxies to Waitress. Serves `:80` for the Let's Encrypt HTTP-01 challenge and 301-redirects everything else to HTTPS. | ~2 MB resident vs. nginx's ~5 MB. |
| **certbot** | Obtains and renews the Let's Encrypt cert via HTTP-01. | No DNS API key needed, fully automatic. |
| **RPi.GPIO** | Talks to GPIO 18 from Python. | In Debian's repo as `python3-rpi.gpio` — no pip build. |

### Port & process layout

```
Internet → :80  → lighttpd  → /.well-known/acme-challenge/  → certbot
                       └→ everything else: 301 → https://
          → :443 → lighttpd  → TLS + reverse proxy → 127.0.0.1:6798
                                              ↓
                                          Waitress → Flask → RPi.GPIO → GPIO 18
```

Only **80** and **443** need to be forwarded on the home router. The
Flask app is bound to `127.0.0.1` only — it is unreachable except via
lighttpd.

---

## Security model

The Pi is now internet-facing, so the setup is hardened:

- **HTTPS only** — lighttpd issues a 301 from `:80` to `:443` and HSTS is
  set with `max-age=31536000` (one year, includes subdomains).
- **Login + cookie** — the control page is `/control` and behind a
  password check. The session cookie is `Secure; HttpOnly; SameSite=Lax`
  with a 1-hour lifetime.
- **CSRF token** — every form (login and trigger) carries a per-session
  token. `RPi.GPIO` will not fire unless the token in the form matches
  the one stored in the session.
- **Rate limit** — 5 failed logins per IP per 5 minutes → 15-minute
  lockout. In-memory only (single-process, single-Pi).
- **Security headers** — `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`,
  `Strict-Transport-Security`, and a tight CSP
  (`default-src 'self'; script-src 'self'; …`).
- **Password + Flask secret in a separate `.env` file** —
  `/opt/relay_web/.env` is `chmod 600` and never committed to git. The
  password is loaded at startup with `dotenv_values` and never written
  to a log line.
- **Constant-time compare** — `hmac.compare_digest` for both password
  and CSRF token, so attackers can't time-side-channel either.
- **No HTTP port for the app** — Flask only listens on `127.0.0.1:6798`.
  The only public surface is lighttpd on `80/443`.
- **No services you don't need** — see
  [`deploy/README-hardening.md`](deploy/README-hardening.md) for the list
  of GUI/printing/Bluetooth services disabled to reduce attack surface.

---

## File layout

```
.
├── relay_web.py             # Flask app, rate limit, CSRF, relay driver
├── templates/
│   ├── control.html         # Big "PRESS" button. Press turns red, releases blue.
│   └── login.html           # Password prompt with CSRF token.
├── systemd/
│   └── relay_web.service    # Waitress running on 127.0.0.1:6798
├── config/
│   ├── garage_vhost.conf    # lighttpd vhost (:80 + :443 reverse proxy)
│   └── lighttpd.conf.main   # main lighttpd config (modules, log dir, etc.)
├── deploy/
│   └── install.sh           # one-shot installer for a fresh Pi
├── .env.example             # template for /opt/relay_web/.env
├── .gitignore
├── LICENSE
└── README.md                # you are here
```

---

## Quick start (fresh Pi)

### 1. Flash Raspbian Lite

Use Raspberry Pi Imager → **Raspberry Pi OS Lite (64-bit)**. In the
"Advanced options" panel, pre-configure:

- Hostname: `garagedoor`
- WiFi SSID + password
- SSH: enabled, password auth **disabled** (we'll add a key)
- Locale + timezone

Boot, then from your laptop:

```bash
ssh shane@garagedoor.local
```

### 2. Add your SSH public key

```bash
mkdir -p ~/.ssh && chmod 700 ~/.ssh
echo "ssh-ed25519 AAAA...your-key..." >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys
```

(Re-enable pubkey auth on the Pi with `sudo sed -i
's/^#\?PasswordAuthentication.*/PasswordAuthentication no/'
/etc/ssh/sshd_config.d/50-cloud-init.conf` and `sudo systemctl restart
ssh`.)

### 3. Clone this repo and run the installer

```bash
sudo apt-get install -y git
git clone https://github.com/<your-user>/garage-door-controller-pi.git
cd garage-door-controller-pi
chmod +x deploy/install.sh
sudo ./deploy/install.sh your.domain.example you@example.com
```

The installer will:

1. Install Python, lighttpd, certbot, RPi.GPIO.
2. Create `/opt/relay_web/` and copy the app + templates.
3. Build a venv and install Waitress.
4. Generate a random password and Flask secret into `/opt/relay_web/.env`
   (mode 600).
5. Install + enable the `relay_web` systemd unit.
6. Configure lighttpd and enable the `ssl`, `redirect`, `proxy` modules.
7. Get a Let's Encrypt cert for your domain.
8. Reload lighttpd and enable `certbot.timer` for auto-renewal.

### 4. Forward ports 80 and 443 on your router

In your home router:

- Forward external `:80` → `<pi-lan-ip>:80`
- Forward external `:443` → `<pi-lan-ip>:443`

(HTTP-01 only needs `:80` reachable from the internet; once the cert is
issued you could close it, but leaving it open is simpler.)

### 5. Test

From your phone (or any browser), open:

```
https://your.domain.example/
```

Log in with the password from `/opt/relay_web/.env`. You should see the
big blue PRESS button. Holding it down should make your garage door
trigger. The page also shows "Last opened: Xs ago" using `localStorage`
on the client.

### 6. Wire up the relay

With the Pi **powered off**, connect the relay module as in the wiring
table above. Power on. The relay should click once when you press the
button. If nothing happens:

```bash
sudo journalctl -u relay_web -f
```

You should see lines like:

```
[trigger] hit at 1718672200.42, auth=True, ON_PI=True
[trigger] firing activate_relay in thread
[relay] thread started, ON_PI=True
[relay] pin 18 before: 1
[relay] setting pin LOW (relay ON)
[relay] setting pin HIGH (relay OFF)
[relay] done
```

If `ON_PI=False` is shown, RPi.GPIO failed to import — most often
because you're not on a Pi, or the package isn't installed.

---

## Day-to-day

| Task | Command |
|------|---------|
| View live logs | `sudo journalctl -u relay_web -f` |
| Restart the app | `sudo systemctl restart relay_web` |
| Edit the password | `sudo nano /opt/relay_web/.env` then `sudo systemctl restart relay_web` |
| Check the cert | `sudo certbot certificates` |
| Force renewal test | `sudo certbot renew --dry-run` |
| See current GPIO state | `sudo python3 -c "import RPi.GPIO as G; G.setmode(G.BCM); G.setup(18, G.OUT); print(G.input(18))"` |

---

## Customising the UI

- **Button label / icon** — edit `templates/control.html`. The icon is
  the `<span class="icon">` element. To use an emoji, just paste it in;
  to use text, set `.icon` CSS to a sensible `font-size` (e.g. `42px`
  bold caps) and remove the upward `transform: translateY` nudge that
  exists for emoji glyphs.
- **Pulse length** — `time.sleep(1)` in `activate_relay()`. Change to
  `0.5` for a quick tap, `2.0` for a long hold.
- **Header text** — the `<h1>Garage Door</h1>` line in
  `templates/control.html`. CSS for it is the `h1 { … }` block at the
  top of the same file.
- **Idle / pressed colours** — the two `background: radial-gradient(…)`
  declarations on `button` and `button:active` in
  `templates/control.html`.

---

## Known gotchas

- **Pi Zero W has no ethernet.** If you disable `wpa_supplicant` or
  `NetworkManager` over SSH, the box goes offline and you have to pull
  the SD card. Don't.
- **`lighttpd` cert reloads don't happen automatically** when certbot
  renews. The default certbot deploy hook in `deploy/install.sh` adds a
  `systemctl reload lighttpd` after each renewal — keep it.
- **Multiple processes binding to :443** — if you previously had the
  UniFi controller (or anything else) on the Pi's :443, the installer
  conflicts. Move those to other ports first.
- **RPi.GPIO needs root** — the systemd unit runs as `root` for that
  reason. If you'd rather run as `www-data`, set up a `gpio` group with
  the right udev rules (`/etc/udev/rules.d/99-gpio.rules`).
- **flask render_template caches on the Pi** — if you edit a template
  and don't see the change, `sudo touch /opt/relay_web/templates/<file>`
  or restart the service. (Flask's Jinja auto-reload is OFF in
  production mode.)

---

## License

MIT. See [`LICENSE`](LICENSE).
