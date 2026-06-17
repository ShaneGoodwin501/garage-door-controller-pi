#!/bin/bash
# install.sh — deploy the Garage Door Controller on a fresh Raspberry Pi OS
# Tested on Raspbian 12 (bookworm) on a Pi Zero W, kernel 6.12.x.
# Run as root: sudo ./deploy/install.sh your.domain.example [email-for-letsencrypt]
set -euo pipefail

DOMAIN="${1:?usage: sudo ./deploy/install.sh <domain> <email>}"
EMAIL="${2:?usage: sudo ./deploy/install.sh <domain> <email>}"

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_DIR="/opt/relay_web"
SERVICE_USER="www-data"

echo "==> Installing system packages"
apt-get update
apt-get install -y \
    python3 python3-venv python3-pip python3-dotenv python3-flask \
    python3-rpi.gpio \
    lighttpd certbot \
    git

echo "==> Creating app directory $APP_DIR"
install -d -m 755 -o root -g "$SERVICE_USER" "$APP_DIR"
install -d -m 755 -o root -g "$SERVICE_USER" "$APP_DIR/templates"
install -d -m 750 -o root -g "$SERVICE_USER" "$APP_DIR/venv"

echo "==> Copying application files"
cp "$REPO_DIR/relay_web.py" "$APP_DIR/relay_web.py"
chmod 644 "$APP_DIR/relay_web.py"
cp "$REPO_DIR/templates/"*.html "$APP_DIR/templates/"
chmod 644 "$APP_DIR/templates/"*.html

echo "==> Creating Python venv and installing waitress"
sudo -u "$SERVICE_USER" python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --upgrade pip
"$APP_DIR/venv/bin/pip" install waitress

echo "==> Generating .env (edit /opt/relay_web/.env to set a real password)"
if [ ! -f "$APP_DIR/.env" ]; then
    PW=$(python3 -c "import secrets; print(secrets.token_urlsafe(18))")
    SK=$(python3 -c "import secrets; print(secrets.token_hex(32))")
    cat > "$APP_DIR/.env" <<EOF
GARAGE_PASSWORD=$PW
FLASK_SECRET_KEY=$SK
EOF
    chmod 600 "$APP_DIR/.env"
    chown root:"$SERVICE_USER" "$APP_DIR/.env"
    echo "    Generated random password — see /opt/relay_web/.env"
fi

echo "==> Installing systemd unit"
cp "$REPO_DIR/systemd/relay_web.service" /etc/systemd/system/relay_web.service
systemctl daemon-reload
systemctl enable relay_web.service
systemctl restart relay_web.service

echo "==> Configuring lighttpd"
# Enable the modules we need
lighttpd-enable-mod ssl
lighttpd-enable-mod redirect
lighttpd-enable-mod accesslog
lighttpd-enable-mod alias

# Add reverse-proxy module (built-in, just enable mod proxy)
if ! grep -q "mod_proxy" /etc/lighttpd/conf-enabled/10-proxy.conf 2>/dev/null; then
    cat > /etc/lighttpd/conf-enabled/10-proxy.conf <<'EOF'
server.modules += ( "mod_proxy" )
EOF
fi

cp "$REPO_DIR/config/garage_vhost.conf" /etc/lighttpd/conf-enabled/garage_vhost.conf
# Adjust the vhost server name to your domain
sed -i "s|shane-ai.com|$DOMAIN|g" /etc/lighttpd/conf-enabled/garage_vhost.conf

echo "==> Allowing HTTP-01 challenge through the existing vhost"
# The garage_vhost.conf already serves ACME challenges from /var/www/html,
# so no extra config needed.

echo "==> Obtaining Let's Encrypt certificate"
certbot certonly --webroot -w /var/www/html -d "$DOMAIN" \
    --email "$EMAIL" --agree-tos --no-eff-email

echo "==> Hooking up the cert paths in the vhost"
sed -i "s|shane-ai.com|$DOMAIN|g" /etc/lighttpd/conf-enabled/garage_vhost.conf

# Test config and reload
lighttpd -t -f /etc/lighttpd/lighttpd.conf && systemctl restart lighttpd

echo "==> Enabling cert auto-renewal"
systemctl enable certbot.timer
systemctl start  certbot.timer

echo
echo "=== Install complete ==="
echo "Local check:  curl http://127.0.0.1:6798/healthz   (should print 'ok')"
echo "Public check: https://$DOMAIN/                    (login form)"
echo "Password is in: $APP_DIR/.env (mode 600)"
echo "Logs:  sudo journalctl -u relay_web -f"
echo "        sudo tail -f /var/log/lighttpd/access.log"
