#!/bin/sh
# Requisitos de Docker rootless en Ubuntu 26.04 (se ejecuta UNA vez, con sudo):
#   sudo sh scripts/rootless-prereqs.sh
set -eu
[ "$(id -u)" = 0 ] || { echo "Ejecuta con sudo"; exit 1; }

# 1) Red de espacio de usuario para el daemon rootless
apt-get install -y slirp4netns

# 2) Ubuntu 26.04 ya trae su perfil de AppArmor para rootlesskit (/etc/apparmor.d/rootlesskit).
#    Un segundo perfil para el mismo binario provoca "conflicting profile attachments" y rompe userns.
rm -f /etc/apparmor.d/usr.bin.rootlesskit
systemctl restart apparmor.service
echo "Listo: slirp4netns instalado y sin perfil duplicado de AppArmor."
