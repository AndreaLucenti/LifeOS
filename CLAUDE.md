# Life OS

- La pagina è `index.html` (un solo file, niente build). La stessa pagina gira sul server (con login) e dentro claude.ai.
- Sul server (lifeos.lucenti.me) il servizio è `server/accesso.py` (Python, solo libreria standard). Prima di toccare il salvataggio (`save`, `get`, `srvFlush`, chiavi dei dati), `window.LIFEOS_PROFILO` o la riga `<meta charset="utf-8">` in testa a `index.html`, leggi `docs/server.md`.
- Se modifichi `server/accesso.py`, aggiorna anche `docs/server.md`. Sul server non si installa da solo: serve un riavvio, da confermare prima.
- Se cambi il formato di un dato già salvato, la pagina deve saper leggere anche quello vecchio.
