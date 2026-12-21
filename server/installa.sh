#!/bin/sh
# Prima installazione di Life OS sul server (come root). Si può rilanciare: non sovrascrive utenti né dati.
# Uso: sh /opt/lifeos/repo/server/installa.sh <primo-utente>
# Non tocca Caddy né il DNS: vedi docs/server.md, «Prima installazione».
set -eu
UTENTE="${1:-}"
[ "$(id -u)" = 0 ] || { echo "Va lanciato come root."; exit 1; }
[ -n "$UTENTE" ] || { echo "Uso: sh $0 <primo-utente>"; exit 1; }
REPO=/opt/lifeos/repo
[ -f "$REPO/index.html" ] || { echo "Prima clona il repository in $REPO."; exit 1; }

id lifeosacc >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin lifeosacc
install -d -m 700 -o lifeosacc -g lifeosacc /etc/lifeos-accesso
install -d -m 755 /opt/lifeos-accesso /var/www/lifeos
install -m 644 "$REPO/server/accesso.py" /opt/lifeos-accesso/accesso.py
install -m 755 "$REPO/server/aggiorna.sh" /opt/lifeos/aggiorna.sh
install -m 644 "$REPO/index.html" "$REPO/sw.js" "$REPO/manifest.webmanifest" /var/www/lifeos/
install -d -m 755 /var/www/lifeos/icons
install -m 644 "$REPO"/icons/*.png /var/www/lifeos/icons/
install -m 644 "$REPO/server/lifeos-accesso.service" /etc/systemd/system/lifeos-accesso.service

export ACCESSO_UTENTI=/etc/lifeos-accesso/utenti.json
if python3 /opt/lifeos-accesso/accesso.py elenco | cut -f1 | grep -qx "$UTENTE"; then
    echo "L'utente $UTENTE esiste già: lo lascio com'è."
else
    echo "Scegli la password per $UTENTE:"
    python3 /opt/lifeos-accesso/accesso.py aggiungi "$UTENTE"
    python3 /opt/lifeos-accesso/accesso.py admin "$UTENTE"
fi
chown lifeosacc:lifeosacc /etc/lifeos-accesso/utenti.json

systemctl daemon-reload
systemctl enable --now lifeos-accesso
sleep 1
systemctl is-active --quiet lifeos-accesso && echo "Servizio lifeos-accesso attivo su 127.0.0.1:8773." \
    || { echo "Il servizio non è partito: journalctl -u lifeos-accesso -n 30"; exit 1; }
echo "Ultimo passo: aggiungi $REPO/server/Caddyfile.lifeos a /etc/caddy/Caddyfile (dopo un backup) e il record DNS lifeos."
