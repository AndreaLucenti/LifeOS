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
| `server/aggiorna.sh` | `/opt/lifeos/aggiorna.sh`: `git pull` in `/opt/lifeos/repo` e copia di `index.html`, `sw.js`, `manifest.webmanifest`, `icons/`, `vendor/` |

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
| `GET /sw.js`, `/manifest.webmanifest`, `/icons/<nome>.png`, `/vendor/gsap.min.js`, `/vendor/Flip.min.js`, `/vendor/lenis.min.js` | no | file dell'app installabile, letti dalla stessa cartella di `index.html` (`Cache-Control: no-cache`) |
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
`dAAAA-MM-GG` (un giorno), `fAAAA-MM` (i movimenti di un mese), `wAAAA-MM-GG` (la revisione della settimana che inizia quel lunedì). Ogni valore ha `t`, il momento dell'ultima
modifica: tra copia locale e server vince il più recente. Se cambia il formato di un dato, la pagina deve
saper leggere anche quello vecchio.

Nella pagina passa tutto da `save(k)`: raggruppa le modifiche (800 ms), le invia, ritenta. La copia locale è
`localStorage` `lifeos:<utente>:<chiave>`, con `lifeos:<utente>:~attesa` per le modifiche non ancora arrivate.
Risposte: 204 salvato; 401 sessione scaduta (ritenta ogni 5 s); 403 account sospeso (smette); 409 altro utente
collegato (smette); altro o rete assente: ritenta ogni 10 s.

## App installabile

Sul server la pagina aggiunge da sé (solo se c'è `LIFEOS_PROFILO`) il link a `manifest.webmanifest`, le icone e
`theme-color`, e registra `sw.js`. Dentro claude.ai non fa nulla di questo. In **Io** c'è «Installa Life OS» quando il
browser lo permette, altrimenti le istruzioni (su iPhone: Safari, Condividi, «Aggiungi alla schermata Home»).

`sw.js` è lo stesso di Abisso: la pagina e `/api/profilo.js` si chiedono prima alla rete e la copia in cache si usa solo
offline (o con 304); il profilo va in cache solo se la risposta ha `X-Lifeos-Profilo`. `/accesso/*` e il resto di
`/api/*` non passano mai dalla cache. L'impronta della pagina (`X-Lifeos-Versione`) è la stessa dell'`ETag` del server:
**se cambia il calcolo dell'`ETag` va cambiato anche `sw.js`**. Quando cambiano i file messi in cache va aumentata
`VERSIONE`. Uscendo (`/accesso/esci`) la pagina di login svuota la cache. Offline le modifiche restano nella copia locale
e partono al ritorno della rete.

**Animazioni e scorrimento**: in `vendor/` ci sono GSAP 3.15.1 (`gsap.min.js` e il plugin `Flip.min.js`, dal pacchetto
npm `gsap`) e Lenis 1.3.30 (`lenis.min.js`, dal pacchetto npm `lenis`, licenza MIT), copiati tali e quali. Sul server
la pagina li carica da lì, dentro claude.ai da jsDelivr con lo stesso numero di versione e il controllo di integrità
(SRI) scritto in `index.html`: se aggiorni un file in `vendor/` aggiorna anche versione e impronta lì. Si caricano dopo
la pagina e non sono indispensabili: se non arrivano (servizio non ancora riavviato, rete assente al primo avvio) l'app
funziona uguale, senza movimento. Con «riduci movimento» Lenis non parte. Alcuni effetti (scintille, titolo che entra a
fuoco, avviso da scorrere via, riga sulle abitudini fatte) sono adattati da React Bits (MIT + Commons Clause): la nota
è nel codice, vicino alle funzioni.

Un nuovo file statico non viene servito finché non lo si aggiunge a `FILE_APP` o a `ICONA` in `server/accesso.py`
e a `aggiorna.sh`.

## Prima installazione (come root)

```bash
git clone https://github.com/AndreaLucenti/LifeOS.git /opt/lifeos/repo
sh /opt/lifeos/repo/server/installa.sh luce
```

`server/installa.sh` crea l'utente di sistema `lifeosacc` e le cartelle, installa servizio, pagina e `aggiorna.sh`,
crea il primo utente come amministratore (chiede la password) e avvia `lifeos-accesso`. Si può rilanciare:
non tocca utenti e dati già presenti.

Poi aggiungi il blocco di `server/Caddyfile.lifeos` a `/etc/caddy/Caddyfile` (prima un backup `.bak-<data>`),
crea il record DNS `lifeos` su Cloudflare come per `abisso`, e `systemctl reload caddy`.
Se il dominio è un altro, cambialo nel blocco Caddy e imposta `Environment=LIFEOS_ORIGINE=https://…` nella unit.

## Pubblicare

- **Pagina** (`index.html`): push su GitHub, poi sul server `/opt/lifeos/aggiorna.sh`. Nessun riavvio.
- **Servizio** (`server/accesso.py`): dopo il push, sul server
  `install -m 644 server/accesso.py /opt/lifeos-accesso/accesso.py && systemctl restart lifeos-accesso`
  (da confermare prima). Le sessioni sono su disco e restano valide.
- **Aspetto**: le pagine di accesso hanno il loro CSS dentro `accesso.py` (costante `CSS`). Usa gli stessi colori di `index.html` (fondo `#06070b`, card `#131722` con ombra neutra, superfici neutre, un solo accento `#aab5ff`): se cambi la palette della pagina, cambia anche questa, e il `theme-color` in `index.html`, `accesso.py` e `manifest.webmanifest`.

## Provare il servizio in locale

```bash
mkdir -p /tmp/lifeos-prova/stato
export ACCESSO_UTENTI=/tmp/lifeos-prova/utenti.json STATE_DIRECTORY=/tmp/lifeos-prova/stato \
       ACCESSO_PORTA=18773 LIFEOS_PAGINA=$PWD/index.html LIFEOS_ORIGINE=http://localhost:18773
python3 server/accesso.py aggiungi prova --genera    # stampa una password casuale
python3 server/accesso.py                            # poi http://localhost:18773/
```

Il cookie è `__Host-` e quindi `Secure`: usa `localhost` (che il browser tratta come sicuro), non `127.0.0.1`.
