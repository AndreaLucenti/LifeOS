# Life OS sul server (lifeos.lucenti.me)

Come Life OS viene servito, come parla con il server e cosa non va rotto quando si cambia la pagina.
Il servizio è una copia adattata di quello di Abisso di Brace (`abisso-di-brace/server/accesso.py`):
stessi login, sessioni e gestione utenti, senza «master» e senza blocco per inattività.

## Panorama

```
browser ──► Cloudflare ──► Caddy (lifeos.lucenti.me) ──► lifeos-accesso (127.0.0.1:8773)
                                                           ├─ login, sessioni, gestione utenti
                                                           ├─ la pagina, con il profilo dell'utente
                                                           └─ dati per utente
```

| File nel repository | Sul server |
|---|---|
| `server/accesso.py` | `/opt/lifeos-accesso/accesso.py`: il servizio, Python solo libreria standard |
| `server/lifeos-accesso.service` | `/etc/systemd/system/lifeos-accesso.service`: utente `lifeosacc`, sandbox systemd |
| `server/Caddyfile.lifeos` | blocco `lifeos.lucenti.me` in `/etc/caddy/Caddyfile` (usa lo snippet `ip-vero` già definito lì per Abisso) |
| `server/aggiorna.sh` | `/opt/lifeos/aggiorna.sh`: `git pull` in `/opt/lifeos/repo` e copia di `index.html` |

Dati che stanno **solo** sul server, mai nel repository:

- `/etc/lifeos-accesso/utenti.json`: utenti, impronte scrypt delle password, ruoli;
- `/var/lib/lifeos-accesso/sessioni.json`: sessioni (solo l'hash dei token);
- `/var/lib/lifeos-accesso/dati/<utente>.json`: tutti i dati di ogni utente;
- `/var/lib/lifeos-accesso/registro-blocchi.log`: chi ha bloccato o sbloccato chi.

Per un backup del server basta copiare `/etc/lifeos-accesso/` e `/var/lib/lifeos-accesso/dati/`.

## Percorsi

| Percorso | Login | Cosa fa |
|---|---|---|
| `GET /`, `/index.html` | sì | la pagina con in testa `<script src="/api/profilo.js">`; senza sessione → `/accesso/` |
| `GET /api/profilo.js` | sì | `window.LIFEOS_PROFILO = …`, `no-store`; senza sessione uno script che rimanda al login |
| `POST /api/dati` | sì | salva i dati (vedi sotto) |
| `/accesso/` | no | login («Ricordami» 60 giorni, altrimenti 12 ore; 5 errori in 15 minuti → blocco temporaneo) |
| `/accesso/esci` | | chiude la sessione |
| `/accesso/account` | sì | cambio della propria password, Esci |
| `/accesso/utenti` | admin | crea, nuova password, scollega, blocca/sblocca, rimuovi, amministratore sì/no |

Tutto il resto risponde 404.

## Il profilo: `window.LIFEOS_PROFILO`

Il servizio inserisce `<script src="/api/profilo.js"></script>` subito dopo `<meta charset="utf-8">\n`:
**quella riga deve restare identica in testa a `index.html`**.

```js
window.LIFEOS_PROFILO = {
  utente: "luce",
  admin: true,
  csrf: "lifeos",
  dati: { "cfg": "{…}", "d2026-12-21": "{…}", "f2026-12": "{…}", … }   // chiave → JSON in stringa
};
```

Senza profilo (aperta come file o dentro claude.ai) la pagina usa il database dell'account Claude, se c'è,
altrimenti solo `localStorage`.

## Dati: `POST /api/dati`

- corpo JSON `{ "chiave": "valore stringa" | null }`, al massimo 50 chiavi; `null` cancella;
- intestazioni `Content-Type: application/json`, `X-Csrf: lifeos`, `X-Utente: <utente>`;
- chiavi `[a-z][a-z0-9-]{0,39}`; valore al massimo 512 KB; tutti i dati di un utente al massimo 16 MB.

Chiavi usate: `cfg` (impostazioni, abitudini, serie, ruota della vita), `inbox`, `events` (agenda), `notes`,
`goals`, `maps`, `score` (percentuale di ogni giorno), `fin` (categorie, salvadanai, spese fisse),
`dAAAA-MM-GG` (un giorno), `fAAAA-MM` (i movimenti di un mese). Ogni valore ha `t`, il momento dell'ultima
modifica: tra copia locale e server vince il più recente. Se cambia il formato di un dato, la pagina deve
saper leggere anche quello vecchio.

Nella pagina passa tutto da `save(k)`: raggruppa le modifiche (800 ms), le invia, ritenta. La copia locale è
`localStorage` `lifeos:<utente>:<chiave>`, con `lifeos:<utente>:~attesa` per le modifiche non ancora arrivate.
Risposte: 204 salvato; 401 sessione scaduta (ritenta ogni 5 s); 403 account sospeso (smette); 409 altro utente
collegato (smette); altro o rete assente: ritenta ogni 10 s.

## Prima installazione (come root)

```bash
useradd --system --no-create-home --shell /usr/sbin/nologin lifeosacc
install -d -m 700 -o lifeosacc -g lifeosacc /etc/lifeos-accesso
install -d -m 755 /opt/lifeos /opt/lifeos-accesso /var/www/lifeos
git clone https://github.com/AndreaLucenti/LifeOS.git /opt/lifeos/repo
install -m 644 /opt/lifeos/repo/server/accesso.py /opt/lifeos-accesso/accesso.py
install -m 755 /opt/lifeos/repo/server/aggiorna.sh /opt/lifeos/aggiorna.sh
install -m 644 /opt/lifeos/repo/index.html /var/www/lifeos/index.html
install -m 644 /opt/lifeos/repo/server/lifeos-accesso.service /etc/systemd/system/
ACCESSO_UTENTI=/etc/lifeos-accesso/utenti.json python3 /opt/lifeos-accesso/accesso.py aggiungi luce
ACCESSO_UTENTI=/etc/lifeos-accesso/utenti.json python3 /opt/lifeos-accesso/accesso.py admin luce
chown lifeosacc:lifeosacc /etc/lifeos-accesso/utenti.json
systemctl daemon-reload && systemctl enable --now lifeos-accesso
```

Poi aggiungi il blocco di `server/Caddyfile.lifeos` a `/etc/caddy/Caddyfile` (prima un backup `.bak-<data>`),
crea il record DNS `lifeos` su Cloudflare come per `abisso`, e `systemctl reload caddy`.
Se il dominio è un altro, cambialo nel blocco Caddy e imposta `Environment=LIFEOS_ORIGINE=https://…` nella unit.

## Pubblicare

- **Pagina** (`index.html`): push su GitHub, poi sul server `/opt/lifeos/aggiorna.sh`. Nessun riavvio.
- **Servizio** (`server/accesso.py`): dopo il push, sul server
  `install -m 644 server/accesso.py /opt/lifeos-accesso/accesso.py && systemctl restart lifeos-accesso`
  (da confermare prima). Le sessioni sono su disco e restano valide.

## Provare il servizio in locale

```bash
mkdir -p /tmp/lifeos-prova/stato
export ACCESSO_UTENTI=/tmp/lifeos-prova/utenti.json STATE_DIRECTORY=/tmp/lifeos-prova/stato \
       ACCESSO_PORTA=18773 LIFEOS_PAGINA=$PWD/index.html LIFEOS_ORIGINE=http://localhost:18773
python3 server/accesso.py aggiungi prova --genera    # stampa una password casuale
python3 server/accesso.py                            # poi http://localhost:18773/
```

Il cookie è `__Host-` e quindi `Secure`: usa `localhost` (che il browser tratta come sicuro), non `127.0.0.1`.
