#!/bin/sh
# Run on a dedicated VM with Docker Compose and a DNS record pointing to it.
set -eu
cd "$(dirname "$0")/.."
docker compose version >/dev/null
if [ ! -f .env ]; then
  host=${1:-}
  if ! printf '%s\n' "$host" | grep -Eq '^([a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?\.)+[a-zA-Z]{2,}$'; then
    echo 'İlk kurulum için sunucuya yönlendirilmiş alan adını yazın. Örnek: ./deploy/start.sh arsiv.example.org' >&2
    exit 1
  fi
  umask 077
  secret=$(openssl rand -hex 32)
  password=$(openssl rand -hex 24)
  (
    set -C
    printf 'SITE_HOST=%s\nSESTOMPE_SECRET=%s\nSESTOMPE_ADMIN_PASS=%s\n' "$host" "$secret" "$password" > .env
  )
  echo 'Yönetici parolası sunucudaki .env dosyasına kaydedildi. Bu dosyayı paylaşmayın.'
elif [ -n "${1:-}" ] && ! grep -Fqx "SITE_HOST=$1" .env; then
  echo 'Mevcut .env korundu. Alan adını bu dosyadan kontrol edin.' >&2
  exit 1
fi
docker compose config --quiet
docker compose up -d --build --wait --wait-timeout 180
docker compose ps
