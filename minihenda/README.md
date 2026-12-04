# Variante minihenda

Adaptación del stack original: Seerr (en vez de Jellyseerr), gluetun + ProtonVPN (WireGuard con NAT-PMP) para qBittorrent,
FlareSolverr, Recyclarr (perfiles TRaSH, incl. anime) y Caddy con subdominios por servicio.

## Instalación rápida

```bash
git clone https://github.com/henryd24/media-stack.git && cd media-stack/minihenda
./scripts/install.sh        # 1ª vez: crea .env y vpn.env y se detiene
$EDITOR .env vpn.env        # TZ, DATA_DIR y tu WIREGUARD_PRIVATE_KEY de ProtonVPN
./scripts/install.sh        # 2ª vez: carpetas, docker compose up -d y configuración por API
```

`install.sh` conecta Prowlarr ↔ Sonarr/Radarr ↔ qBittorrent, sincroniza los perfiles TRaSH con Recyclarr y aplica la
preferencia de idioma (abajo). Es idempotente: puedes repetirlo. Sin credenciales en el repo; `config/` y `data/` no se versionan.
Falta por UI: indexers en Prowlarr, Bazarr (proveedores y subtítulos), Seerr (login Jellyfin) y bibliotecas en Jellyfin.
Con Docker rootless mira `docs/ROOTLESS.md`.

## Preferencia de idioma (latino + original)

Se crean dos formatos personalizados en Radarr y Sonarr (perfiles `HD/UHD Bluray + WEB` y `WEB-1080p/2160p`):

| Formato | Detecta | Puntaje |
|---|---|---|
| Latino + Original (Dual/Multi) | "Latino"/"LATAM" junto con "Dual", "Multi" o "English" | +1000 |
| Solo Latino (sin idioma original) | Doblaje latino sin el idioma original | −10000 (se rechaza) |

Si hay un release dual se prefiere; si no, se baja el idioma original (normalmente inglés) y Bazarr pone subtítulos.
Límites: depende del título del release, y la calidad pesa más que el puntaje. Para otro idioma edita `LANG_TERM` en
`scripts/configure.py`. Los YAML de `recyclarr/` llevan `reset_unmatched_scores.except` para que la sincronización diaria no borre los puntajes.

## Subtítulos (Bazarr)

`configure.py` activa la sincronización automática de subtítulos con el audio (ffsubsync) y baja el puntaje mínimo de
series a 80, para evitar subtítulos desfasados y que falten en español. Los ya descargados se sincronizan desde Bazarr (acción "Sync").

Recyclarr usa alias de red (`sonarr-4k`, `sonarr-anime`, `radarr-4k`) porque ignora varias instancias con la misma URL.
