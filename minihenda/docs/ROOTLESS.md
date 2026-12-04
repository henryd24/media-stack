# Docker rootless para el media-stack

Estado: el media-stack corre en un **segundo daemon Docker rootless** (socket `/run/user/1000/docker.sock`,
contexto `rootless`). El resto de servicios sigue en el Docker normal (root) hasta migrarlos.

## Qué se hizo
- Requisitos (una vez, con sudo): `slirp4netns`. Ubuntu 26.04 ya trae el perfil de AppArmor de rootlesskit;
  **no crear otro** (da `conflicting profile attachments` y rompe los user namespaces).
- `dockerd-rootless-setuptool.sh install --force` (el daemon root sigue activo) y servicio de usuario habilitado
  (`systemctl --user enable docker`, linger activado).
- Contexto por defecto sin cambios; el stack se maneja con `scripts/dc` (= `docker --context rootless compose`).
- `PUID=PGID=0` en `.env`: en rootless el root del contenedor es tu usuario en el host; un UID 1000 *dentro* del
  contenedor sería un UID subordinado (100999) que no puede escribir en tus archivos.
- Carpetas creadas por root en el daemon viejo (`config/gluetun/servers`) se apartaron (`*.old-root`).

## Cosas a recordar
- Dockge (daemon root) ya no ve el media-stack; se gestiona con `scripts/dc`.
- Los puertos publicados (`127.0.0.1:...`) siguen funcionando para Caddy.
- `docker logs` / `exec` del stack: `docker --context rootless ...`.
- Rollback: `compose.yaml.bak-rootful` y `.env.bak-rootful`; `docker --context rootless compose down` y luego `docker compose up -d`
  (con PUID/PGID=1000).

## Plan para el resto de servicios (por riesgo, de menor a mayor)
Pendiente de validar cada paso; no se ha migrado nada de esto.

| Servicio | Qué complica | Plan |
|---|---|---|
| Stirling PDF, Descargas, OpenCut | Solo mapeo de UID de volúmenes | Migrar primero, con PUID/usuario 0 donde haya bind mounts |
| Filebrowser | Monta tu carpeta personal (`$HOME`) | Mismo patrón; con usuario 0 en contenedor ve tus archivos como dueño |
| Homepage y Dockge | Montan `docker.sock` (equivale a root del host) | Apuntarlos a `/run/user/1000/docker.sock`: ya solo dan acceso a tu usuario, no a root. Dockge solo gestiona el daemon al que se conecta |
| Syncthing | Puertos 22000 y descubrimiento UDP 21027 | 22000 funciona; el descubrimiento local por broadcast necesita red host |
| Caddy | `network_mode: host` y puerto 80 | Docker >= 29.5 comparte de verdad la red del host en rootless. Hace falta `net.ipv4.ip_unprivileged_port_start=80` (sysctl) o `setcap cap_net_bind_service` en rootlesskit. Migrar al final: sirve a todos |
| Jellyfin | GPU `/dev/dri` (grupo `render`) | El acceso al render node puede fallar en rootless; probar VAAPI y, si no va, dejarlo en el daemon root o nativo |
| Samba | Puerto 445 | Se descarta (no se usa) |

Cierre: cuando todo esté migrado, `sudo systemctl disable --now docker.service docker.socket` y quitar a tu usuario
del grupo `docker`; así se elimina el acceso equivalente a root.
