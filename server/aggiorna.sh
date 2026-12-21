#!/bin/sh
# Aggiorna Life OS dal repository GitHub e pubblica la pagina (non serve riavviare il servizio).
# Installato sul server come /opt/lifeos/aggiorna.sh; il repository è clonato in /opt/lifeos/repo.
# Il servizio (server/accesso.py) NON viene installato da qui: richiede un riavvio, da confermare prima.
set -eu
cd /opt/lifeos/repo
git pull --ff-only
install -m 644 index.html /var/www/lifeos/index.html
for f in sw.js manifest.webmanifest; do [ -f "$f" ] && install -m 644 "$f" /var/www/lifeos/"$f"; done
if [ -d icons ]; then
    install -d -m 755 /var/www/lifeos/icons
    for f in icons/*.png; do [ -f "$f" ] && install -m 644 "$f" /var/www/lifeos/"$f"; done
fi
if [ -d vendor ]; then
    install -d -m 755 /var/www/lifeos/vendor
    for f in vendor/*.js; do [ -f "$f" ] && install -m 644 "$f" /var/www/lifeos/"$f"; done
fi
git log -1 --format='Pubblicato %h: %s'
if [ -f server/accesso.py ] && ! cmp -s server/accesso.py /opt/lifeos-accesso/accesso.py; then
    echo "ATTENZIONE: server/accesso.py è cambiato rispetto al servizio installato."
    echo "  Per installarlo: install -m 644 server/accesso.py /opt/lifeos-accesso/accesso.py && systemctl restart lifeos-accesso"
fi
