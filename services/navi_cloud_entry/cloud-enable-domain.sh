#!/usr/bin/env bash
# Phase 2, after the chosen mainland domain/app access has been cleared for launch.
# Usage: sudo bash cloud-enable-domain.sh DOMAIN [ACME_CONTACT_EMAIL]
set -euo pipefail
umask 077
test "$(id -u)" -eq 0
test "$#" -ge 1 && test "$#" -le 2 || { echo 'Usage: cloud-enable-domain.sh DOMAIN [ACME_CONTACT_EMAIL]'; exit 1; }
NAVI_DOMAIN="$1"
NAVI_ACME_EMAIL="${2:-}"
python3 - "$NAVI_DOMAIN" "$NAVI_ACME_EMAIL" <<'PY'
import re,sys
assert re.fullmatch(r'(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}',sys.argv[1])
assert not sys.argv[2] or re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',sys.argv[2])
PY
export DEBIAN_FRONTEND=noninteractive
if ! command -v certbot >/dev/null; then
    apt-get update -qq
    apt-get install -y --no-install-recommends certbot
fi
nginx -t
systemctl is-active --quiet nginx
test "$(curl -sS --max-time 10 -w '\n%{http_code}' http://127.0.0.1:19010/access/0000000000000000000000000000000000000000000000000000000000000000/vision/health)" = $'{"message":"Not found"}\n404'
NAVI_ACME_ARGS=(--register-unsafely-without-email)
if test -n "$NAVI_ACME_EMAIL"; then
    NAVI_ACME_ARGS=(--email "$NAVI_ACME_EMAIL")
fi
NAVI_BACKUP=$(mktemp -d /root/navi-https-backup.XXXXXX)
if test -e /etc/nginx/sites-available/navi-public; then
    cp -a /etc/nginx/sites-available/navi-public "$NAVI_BACKUP/"
fi
if test -L /etc/nginx/sites-enabled/navi-public; then
    cp -a /etc/nginx/sites-enabled/navi-public "$NAVI_BACKUP/enabled-link"
fi
rollback_navi_config() {
    if test -f "$NAVI_BACKUP/navi-public"; then
        cp -a "$NAVI_BACKUP/navi-public" /etc/nginx/sites-available/navi-public
    else
        rm -f /etc/nginx/sites-available/navi-public
    fi
    if test -L "$NAVI_BACKUP/enabled-link"; then
        cp -a "$NAVI_BACKUP/enabled-link" /etc/nginx/sites-enabled/navi-public
    else
        rm -f /etc/nginx/sites-enabled/navi-public
    fi
    nginx -t && systemctl reload nginx
}
trap 'rollback_navi_config' ERR
install -d -m 755 /var/lib/navi-acme/.well-known/acme-challenge
cat >/etc/nginx/sites-available/navi-public <<CONF
server {
    listen 80;
    server_name $NAVI_DOMAIN;
    access_log off;
    error_log /var/log/nginx/navi-error.log crit;
    location ^~ /.well-known/acme-challenge/ { root /var/lib/navi-acme; }
    location / { return 404; }
}
CONF
ln -sfn /etc/nginx/sites-available/navi-public /etc/nginx/sites-enabled/navi-public
nginx -t
systemctl reload nginx
certbot certonly --non-interactive --agree-tos "${NAVI_ACME_ARGS[@]}" --keep-until-expiring \
    --webroot --webroot-path /var/lib/navi-acme --domain "$NAVI_DOMAIN" --cert-name navi-domain
cat >>/etc/nginx/sites-available/navi-public <<'CONF'
server {
    listen 443 ssl;
    server_name NAVI_DOMAIN_PLACEHOLDER;
    ssl_certificate /etc/letsencrypt/live/navi-domain/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/navi-domain/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    access_log off;
    error_log /var/log/nginx/navi-error.log crit;
    client_max_body_size 64m;
    client_body_timeout 30s;
    add_header Referrer-Policy no-referrer always;
    location ~ "^/access/[a-f0-9]{64}/(vision|database)/" {
        proxy_pass http://127.0.0.1:19010;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host 127.0.0.1;
        proxy_set_header X-Forwarded-For "";
        proxy_set_header X-Forwarded-Proto "";
        proxy_request_buffering off;
        proxy_buffering off;
        proxy_read_timeout 190s;
        proxy_send_timeout 190s;
    }
    location / { return 404; }
}
CONF
sed -i "s/NAVI_DOMAIN_PLACEHOLDER/$NAVI_DOMAIN/g" /etc/nginx/sites-available/navi-public
install -d -m 700 /etc/letsencrypt/renewal-hooks/deploy
cat >/etc/letsencrypt/renewal-hooks/deploy/reload-navi <<'HOOK'
#!/bin/sh
set -e
/usr/sbin/nginx -t
/usr/bin/systemctl reload nginx
HOOK
chmod 700 /etc/letsencrypt/renewal-hooks/deploy/reload-navi
nginx -t
systemctl reload nginx
systemctl enable --now certbot.timer
trap - ERR
certbot renew --dry-run
printf '\nNAVI_DOMAIN_HTTPS_READY\n'
