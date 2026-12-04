#!/usr/bin/env bash
# Instalación en un paso: prepara carpetas y .env, levanta el stack y lo configura por API.
# Uso: ./scripts/install.sh      (Docker + plugin compose instalados; ProtonVPN WireGuard key en vpn.env)
set -euo pipefail
cd "$(dirname "$0")/.."

command -v docker >/dev/null || { echo "Falta Docker"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "Falta el plugin docker compose"; exit 1; }

for f in .env vpn.env limpieza.env; do
  [ -f "$f" ] || { cp "$f.example" "$f"; chmod 600 "$f"; echo "Creado $f desde $f.example"; }
done

if ! grep -qE '^WIREGUARD_PRIVATE_KEY=.+' vpn.env; then
  echo "Edita vpn.env y pon tu WIREGUARD_PRIVATE_KEY (ProtonVPN con NAT-PMP). Revisa también .env (TZ, DATA_DIR)."
  echo "Luego vuelve a ejecutar: ./scripts/install.sh"; exit 1
fi
# compose necesita que recyclarr.env exista para arrancar; configure.py lo rellena con las API keys reales
[ -f recyclarr.env ] || { cp recyclarr.env.example recyclarr.env; PROVISIONAL=1; }

./scripts/init-dirs.sh
docker compose up -d
echo "Esperando ~60 s a que arranquen los servicios..."; sleep 60
[ "${PROVISIONAL:-0}" = 1 ] && rm -f recyclarr.env
python3 -I scripts/configure.py
