#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 2 ]; then
  echo "Usage: $0 <DOMAIN> <EMAIL>"
  exit 1
fi

DOMAIN="$1"
EMAIL="$2"
NGINX_CONF="/etc/nginx/sites-available/versus-ai.conf"
ENV_FILE="/opt/versus_ai/.env"

mkdir -p /var/www/certbot

certbot certonly \
  --webroot \
  -w /var/www/certbot \
  -d "$DOMAIN" \
  --email "$EMAIL" \
  --agree-tos \
  --non-interactive \
  --keep-until-expiring

sed -i "s|server_name _;|server_name ${DOMAIN};|g" "$NGINX_CONF"
sed -i "s|ssl_certificate     /etc/versus-tls/fullchain.pem;|ssl_certificate     /etc/letsencrypt/live/${DOMAIN}/fullchain.pem;|g" "$NGINX_CONF"
sed -i "s|ssl_certificate_key /etc/versus-tls/privkey.pem;|ssl_certificate_key /etc/letsencrypt/live/${DOMAIN}/privkey.pem;|g" "$NGINX_CONF"

nginx -t
systemctl enable --now certbot.timer
systemctl reload nginx

if [ -f "$ENV_FILE" ]; then
  sed -i '/^VERSUS_PUBLIC_URL=/d' "$ENV_FILE"
  sed -i '/^GOOGLE_REDIRECT_URI=/d' "$ENV_FILE"
  echo "VERSUS_PUBLIC_URL=https://${DOMAIN}" >> "$ENV_FILE"
  echo "GOOGLE_REDIRECT_URI=https://${DOMAIN}/auth/google/callback" >> "$ENV_FILE"
  systemctl restart versus-cloud-gateway
fi

echo "HTTPS & Certbot auto-renewal enabled for https://${DOMAIN}"
