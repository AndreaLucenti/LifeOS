"""Accesso con utente e password a Life OS, con i dati di ogni utente salvati sul server.

Copia adattata del servizio di Abisso di Brace (repository abisso-di-brace, server/accesso.py).
La versione di riferimento è server/accesso.py nel repository lifeos; sul server è installata in
/opt/lifeos-accesso/accesso.py. Il contratto con la pagina è descritto in docs/server.md.
Servizio HTTP locale (127.0.0.1:8773); Caddy gli passa tutto il sito:
- GET  /                 Life OS (/var/www/lifeos/index.html) con il profilo dell'utente collegato;
                         chi non è collegato va alla pagina di login.
- GET  /api/profilo.js   window.LIFEOS_PROFILO con tutti i dati dell'utente.
- POST /api/dati         salva i dati dell'utente (JSON {chiave: valore | null}).
- GET  /accesso/         pagina di login; POST /accesso/ controlla utente e password.
- GET  /accesso/esci     chiude la sessione.
- /accesso/account       per chi è collegato: cambio della propria password, Esci.
- /accesso/utenti        solo amministratori: crea utenti, nuove password, scollega, blocca, rimuovi.

I dati stanno in /var/lib/lifeos-accesso/dati/<utente>.json.

Gestione utenti da riga di comando (come root):
    python3 /opt/lifeos-accesso/accesso.py aggiungi <utente> [--genera]   (--genera: password casuale, stampata)
    python3 /opt/lifeos-accesso/accesso.py password <utente>
    python3 /opt/lifeos-accesso/accesso.py rimuovi  <utente>
    python3 /opt/lifeos-accesso/accesso.py elenco
    python3 /opt/lifeos-accesso/accesso.py sessioni      (chi è collegato)
    python3 /opt/lifeos-accesso/accesso.py esci-tutti <utente>
    python3 /opt/lifeos-accesso/accesso.py admin <utente>      (amministratore sì/no)

Le password sono salvate solo come impronta scrypt. Cambiare password o rimuovere un utente
chiude tutte le sue sessioni. Solo libreria standard.
"""
import getpass
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

UTENTI = Path(os.environ.get("ACCESSO_UTENTI", "/etc/lifeos-accesso/utenti.json"))
STATO = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/lifeos-accesso")) / "sessioni.json"
HOST, PORTA = "127.0.0.1", int(os.environ.get("ACCESSO_PORTA", "8773"))
COOKIE = "__Host-lifeos"
PAGINA = Path(os.environ.get("LIFEOS_PAGINA", "/var/www/lifeos/index.html"))
SALVATAGGI = STATO.parent / "dati"
ORIGINE = os.environ.get("LIFEOS_ORIGINE", "https://lifeos.lucenti.me")
CHIAVE_VALIDA = re.compile(r"[a-z][a-z0-9-]{0,39}")   # cfg, inbox, d2026-12-21, f2026-12…
LIMITE_VALORE = 512 * 1024          # un singolo dato (es. le note)
LIMITE_PROFILO = 16 * 1024 * 1024   # tutti i dati di un utente (un giorno pesa meno di 1 KB)
LIMITE_RICHIESTA = 1024 * 1024
FILE_APP = {"/sw.js": "text/javascript; charset=utf-8", "/manifest.webmanifest": "application/manifest+json",
            # GSAP (animazioni) e Lenis (scorrimento), copiati nel repository: la pagina funziona anche se mancano
            "/vendor/gsap.min.js": "text/javascript; charset=utf-8", "/vendor/Flip.min.js": "text/javascript; charset=utf-8",
            "/vendor/lenis.min.js": "text/javascript; charset=utf-8"}
ICONA = re.compile(r"/icons/[a-z0-9-]{1,40}\.png")
DURATA_RICORDA = 60 * 86400        # con "Ricordami"
DURATA_BREVE = 12 * 3600           # senza "Ricordami" (cookie di sessione del browser)
LIMITE_ERRORI = 5                  # tentativi sbagliati per utente o per indirizzo...
FINESTRA = 15 * 60                 # ...in questa finestra, poi blocco fino alla fine della finestra
LIMITE_GLOBALE = 40                # tentativi sbagliati in totale nella finestra
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1, "maxmem": 128 * 1024 * 1024, "dklen": 32}
NOME_VALIDO = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")

blocco = threading.Lock()


# --- archivio -----------------------------------------------------------------

def leggi_json(p: Path, vuoto):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return vuoto


def scrivi_json(p: Path, dati, modo: int) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(dati, f, ensure_ascii=False, indent=1)
        os.chmod(tmp, modo)
        if p.exists() and os.geteuid() == 0:   # da riga di comando: mantieni proprietario e gruppo
            st = p.stat()
            os.chown(tmp, st.st_uid, st.st_gid)
        os.replace(tmp, p)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def impronta(password: str, sale: bytes | None = None) -> str:
    sale = sale or secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode("utf-8"), salt=sale, **SCRYPT)
    return f"scrypt${SCRYPT['n']}${sale.hex()}${h.hex()}"


def controlla_password(password: str, salvata: str) -> bool:
    try:
        _, n, sale, h = salvata.split("$")
        prova = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(sale),
                               **{**SCRYPT, "n": int(n)})
        return hmac.compare_digest(prova.hex(), h)
    except (ValueError, TypeError):
        return False


FALSA = impronta(secrets.token_hex(8))   # per non rivelare con i tempi se l'utente esiste


# --- sessioni ------------------------------------------------------------------

class Sessioni:
    def __init__(self):
        self.dati = leggi_json(STATO, {})
        self.ultimo_salvataggio = 0.0

    def _salva(self, forza=False):
        if forza or time.time() - self.ultimo_salvataggio > 300:
            scrivi_json(STATO, self.dati, 0o600)
            self.ultimo_salvataggio = time.time()

    def crea(self, utente: str, versione: str, ricorda: bool) -> str:
        token = secrets.token_urlsafe(32)
        ora = int(time.time())
        with blocco:
            self.dati[hashlib.sha256(token.encode()).hexdigest()] = {
                "utente": utente, "versione": versione, "creata": ora, "vista": ora,
                "scade": ora + (DURATA_RICORDA if ricorda else DURATA_BREVE), "ricorda": ricorda}
            self._pulisci()
            self._salva(forza=True)
        return token

    def valida(self, token: str | None) -> str | None:
        if not token or len(token) > 100:
            return None
        k = hashlib.sha256(token.encode()).hexdigest()
        utenti = leggi_utenti()
        ora = int(time.time())
        with blocco:
            s = self.dati.get(k)
            if not s:
                return None
            u = utenti.get(s["utente"])
            if u and u.get("bloccato") and s["scade"] >= ora:
                return None
            if s["scade"] < ora or not u or u.get("versione") != s["versione"]:
                self.dati.pop(k, None)
                self._salva(forza=True)
                return None
            if ora - s["vista"] > 3600:
                s["vista"] = ora
                if s.get("ricorda"):           # scadenza scorrevole per chi ha scelto "Ricordami"
                    s["scade"] = ora + DURATA_RICORDA
                self._salva()
            return s["utente"]

    def di_bloccato(self, token: str | None) -> bool:
        """True se il cookie è di una sessione non scaduta di un utente ora bloccato."""
        if not token or len(token) > 100:
            return False
        with blocco:
            s = self.dati.get(hashlib.sha256(token.encode()).hexdigest())
        return bool(s and s["scade"] >= time.time() and leggi_utenti().get(s["utente"], {}).get("bloccato"))

    def ultima_attivita(self) -> dict:
        n = {}
        with blocco:
            for s in self.dati.values():
                n[s["utente"]] = max(n.get(s["utente"], 0), s.get("vista", 0))
        return n

    def chiudi(self, token: str | None) -> None:
        if token:
            with blocco:
                if self.dati.pop(hashlib.sha256(token.encode()).hexdigest(), None):
                    self._salva(forza=True)

    def ricorda(self, token: str | None) -> bool:
        if not token:
            return False
        with blocco:
            return bool(self.dati.get(hashlib.sha256(token.encode()).hexdigest(), {}).get("ricorda"))

    def per_utente(self) -> dict:
        """Sessioni ancora valide per ciascun utente (quelle di una password vecchia non contano)."""
        utenti, ora, n = leggi_utenti(), time.time(), {}
        with blocco:
            for s in self.dati.values():
                u = utenti.get(s["utente"])
                if s["scade"] > ora and u and u.get("versione") == s["versione"]:
                    n[s["utente"]] = n.get(s["utente"], 0) + 1
        return n

    def _pulisci(self):
        ora = time.time()
        for k in [k for k, s in self.dati.items() if s["scade"] < ora]:
            del self.dati[k]


def leggi_utenti() -> dict:
    return leggi_json(UTENTI, {}).get("utenti", {})


# --- limite dei tentativi -----------------------------------------------------------

class Limite:
    def __init__(self):
        self.errori: dict[str, list[float]] = {}

    def _recenti(self, chiave: str) -> list[float]:
        ora = time.time()
        lista = [t for t in self.errori.get(chiave, []) if ora - t < FINESTRA]
        self.errori[chiave] = lista
        return lista

    def bloccato(self, chiavi: list[str]) -> bool:
        with blocco:
            return (any(len(self._recenti(k)) >= LIMITE_ERRORI for k in chiavi)
                    or len(self._recenti("*")) >= LIMITE_GLOBALE)

    def errore(self, chiavi: list[str]) -> None:
        with blocco:
            for k in chiavi + ["*"]:
                self._recenti(k).append(time.time())

    def azzera(self, chiavi: list[str]) -> None:
        with blocco:
            for k in chiavi:
                self.errori.pop(k, None)


SESSIONI, LIMITE = Sessioni(), Limite()


# --- pagine ----------------------------------------------------------------------

SEGRETO = secrets.token_bytes(32)    # per i token anti-falsificazione dei moduli (cambia a ogni avvio)
blocco_utenti = threading.Lock()


def E(s) -> str:
    return html.escape(str(s or ""), quote=True)


def destinazione_sicura(d: str | None) -> str:
    d = (d or "/").strip()
    # caratteri di controllo: «/<tab>/altro.sito» per il browser è «//altro.sito», e un a capo aggiungerebbe intestazioni
    if not d.startswith("/") or d.startswith("//") or "\\" in d or any(ord(c) < 32 or ord(c) == 127 for c in d):
        return "/"
    if urllib.parse.urlsplit(d).path.rstrip("/") in ("/accesso", "/accesso/esci"):
        return "/"
    return d[:500]


def csrf(token: str) -> str:
    return hmac.new(SEGRETO, token.encode(), hashlib.sha256).hexdigest()[:32]


CSS = """
:root{--bg:#06070b;--deep:#040509;--surface:#131722;--line:rgba(238,240,245,.08);--line2:rgba(238,240,245,.14);--fg:#eef0f5;--muted:#a3a9b8;--acc:#aab5ff;--acc-2:#aab5ff;
  --r:10px;--ko:#ec6a6e;--kob:rgba(229,72,77,.14);--ok:#4cc38a;--okb:rgba(76,195,138,.14);color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
  font-family:Manrope,"Segoe UI",system-ui,-apple-system,sans-serif;line-height:1.5}
main{margin:0 auto;padding:24px 16px;display:flex;flex-direction:column;gap:16px;width:100%}
a{color:var(--acc)}
.brand{display:flex;align-items:center;gap:12px}
.brand h1{margin:0;font-family:"Barlow Condensed","Arial Narrow",sans-serif;font-weight:600;font-size:2.2rem;line-height:1.05;color:var(--fg)}
.kicker{margin:0;font-size:.875rem;color:var(--muted)}
.nota{color:var(--muted)}
main{max-width:24rem;min-height:100vh;min-height:100svh;justify-content:center;padding-top:40px}
main.largo{max-width:44rem;min-height:0;justify-content:flex-start}
form.box,.box{display:flex;flex-direction:column;gap:16px;background:var(--surface);
  border:1px solid var(--line);border-radius:16px;padding:20px;
  box-shadow:0 1px 2px rgba(0,0,0,.5),0 12px 32px -16px rgba(0,0,0,.85)}
.box h2{margin:0;font-size:1.1rem;font-weight:500}
label{display:flex;flex-direction:column;gap:6px;font-weight:500;font-size:.875rem}
input[type=text],input[type=password]{font:inherit;font-size:1rem;color:var(--fg);background:var(--deep);
  border:1px solid var(--line);border-radius:var(--r);padding:12px;width:100%;box-sizing:border-box}
input:focus{outline:2px solid var(--acc-2);outline-offset:2px;border-color:var(--line2)}
.ricorda{flex-direction:row;align-items:center;gap:10px;font-weight:400}
.ricorda input{width:20px;height:20px;accent-color:var(--acc)}
.btn{font:inherit;font-weight:500;border:0;cursor:pointer;padding:12px 16px;border-radius:var(--r);
  background:var(--acc);color:#0b0d14;text-decoration:none;text-align:center;display:inline-block}
.btn:hover{background:#bfc7ff}
.btn.sec{background:#1a1e28;color:var(--fg);border:1px solid var(--line)}
.btn.sec:hover{background:#232836}
.btn.ko{background:var(--kob);color:var(--ko);border:1px solid var(--ko)}
.btn.piccolo{padding:8px 12px;font-size:.88rem}
.avviso{padding:8px 12px;border-radius:var(--r);font-size:.92rem;margin:0}
.avviso.err{background:var(--kob);color:var(--ko)} .avviso.ok{background:var(--okb);color:var(--ok)}
.azioni{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.azioni form{margin:0}
.tag.ko{background:var(--kob);color:var(--ko)}
.tag{font-size:.75rem;font-weight:500;padding:2px 8px;border-radius:6px;background:var(--okb);color:var(--ok);vertical-align:middle}
.utente{display:flex;flex-direction:column;gap:10px;padding:16px 0;border-top:1px solid var(--line)}
.utente:first-of-type{border-top:0;padding-top:0}
.utente h3{margin:0;font-size:1.05rem;font-weight:500}
details summary{cursor:pointer;font-weight:500}
details form{margin-top:10px;display:flex;flex-direction:column;gap:10px}
.riga2{display:flex;gap:8px;align-items:end}
.riga2 label{flex:1}
.nota{margin:0}
"""


def pagina(titolo: str, corpo: str, h1: str | None = None, largo: bool = False, pulizia: bool = False) -> bytes:
    script = ('<script>if(window.caches){caches.keys().then(function(k){k.forEach(function(n){caches.delete(n);});});}</script>'
              if pulizia else "")
    return f"""<!DOCTYPE html>
<html lang="it">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<meta name="theme-color" content="#06070b">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Ccircle cx='8' cy='8' r='6' fill='none' stroke='%23aab5ff' stroke-width='2.5'/%3E%3C/svg%3E">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Barlow+Condensed:wght@700&family=Manrope:wght@500;700&display=swap">
<title>{E(titolo)} · Life OS</title>
<style>{CSS}</style>
</head>
<body>
<main{' class="largo"' if largo else ''}>
<header class="brand"><div>
<p class="kicker">Area personale</p><h1>{E(h1 or titolo)}</h1></div></header>
{corpo}
</main>
{script}
</body>
</html>
""".encode("utf-8")


def avviso(err: str = "", ok: str = "") -> str:
    if err:
        return f'<p class="avviso err" role="alert">{E(err)}</p>'
    if ok:
        return f'<p class="avviso ok" role="status">{E(ok)}</p>'
    return ""


def pagina_login(errore: str = "", utente: str = "", dopo: str = "/", uscito: bool = False) -> bytes:
    corpo = f"""{avviso(errore, "Sei uscito" if uscito else "")}
<form class="box" method="post" action="/accesso/">
<input type="hidden" name="dopo" value="{E(dopo)}">
<label>Utente<input type="text" name="utente" value="{E(utente)}" autocomplete="username" autocapitalize="none"
  autocorrect="off" spellcheck="false" required maxlength="32"{"" if utente else " autofocus"}></label>
<label>Password<input type="password" name="password" autocomplete="current-password" required maxlength="200"{" autofocus" if utente else ""}></label>
<label class="ricorda"><input type="checkbox" name="ricorda" value="1" checked>Ricordami su questo dispositivo per 60 giorni</label>
<button class="btn" type="submit">Entra</button>
</form>
<p class="nota">Accesso riservato. Per un account chiedi all'amministratore del sito.</p>"""
    return pagina("Accedi", corpo, h1="Life OS", pulizia=uscito)


def campi_nuova_password(genera: bool = False) -> str:
    bottone = ('<button class="btn sec piccolo genera" type="button" title="Crea una password casuale e la mostra">Genera</button>'
               if genera else "")
    return f"""<div class="riga2"><label>Nuova password (almeno 10 caratteri)<input type="password" name="nuova"
  autocomplete="new-password" required minlength="10" maxlength="200"></label>{bottone}</div>
<label>Ripeti la nuova password<input type="password" name="ripeti" autocomplete="new-password" required minlength="10" maxlength="200"></label>"""


SCRIPT_GENERA = """<script>
document.querySelectorAll(".genera").forEach(function (b) {
  b.addEventListener("click", function () {
    var f = b.closest("form"), c = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789", a = new Uint32Array(14), p = "";
    crypto.getRandomValues(a);
    for (var i = 0; i < a.length; i++) p += c[a[i] % c.length];
    ["nuova", "ripeti"].forEach(function (n) { var x = f.elements[n]; x.value = p; x.type = "text"; });
    f.elements.nuova.select();
  });
});
</script>"""

MESSAGGI_OK = {
    "creato": "Utente {u} creato. Comunicagli utente e password: poi può cambiarla da «Account».",
    "password": "Password di {u} cambiata; le sue sessioni aperte sono state chiuse.",
    "esci": "Tutte le sessioni di {u} sono state chiuse.",
    "rimosso": "Utente {u} rimosso.",
    "admin-si": "{u} ora è amministratore.",
    "admin-no": "{u} non è più amministratore.",
    "bloccato": "{u} è bloccato: non può più entrare e le sue sessioni sono chiuse. I suoi dati restano.",
    "sbloccato": "{u} è sbloccato: può entrare di nuovo e ritrova i suoi dati.",
    "tua-password": "Password cambiata. Gli altri dispositivi collegati con il tuo utente sono stati scollegati.",
}
MESSAGGI_ERR = {
    "sospeso": "Account sospeso. Per informazioni chiedi all'amministratore del sito.",
    "nome": "Nome utente non valido: lettere minuscole, numeri, punto o trattino (max 32).",
    "esiste": "Esiste già un utente con questo nome.",
    "inesistente": "Utente inesistente.",
    "corta": "La password deve avere almeno 10 caratteri.",
    "diverse": "Le due password non coincidono.",
    "attuale": "La password attuale non è corretta.",
    "bloccato": "Troppi tentativi sbagliati. Riprova tra qualche minuto.",
    "te-stesso": "Non puoi farlo sul tuo utente.",
    "scaduto": "Il modulo era scaduto: riprova.",
}


def messaggio(q: dict) -> str:
    u = q.get("u", [""])[0][:32]
    m, e = q.get("m", [""])[0], q.get("e", [""])[0]
    return avviso(MESSAGGI_ERR.get(e, ""), MESSAGGI_OK.get(m, "").replace("{u}", u))


def data(ts) -> str:
    return time.strftime("%d/%m/%Y", time.localtime(ts or 0))


def pagina_account(utente: str, admin: bool, tok: str, q: dict) -> bytes:
    gestione = ('<a class="btn" href="/accesso/utenti">Gestione utenti</a>' if admin else "")
    corpo = f"""{messaggio(q)}
<section class="box">
<p class="nota">Sei entrato come <strong>{E(utente)}</strong>{' <span class="tag">amministratore</span>' if admin else ''}.</p>
<div class="azioni">{gestione}<a class="btn sec" href="/">Torna a Life OS</a><a class="btn ko" href="/accesso/esci">Esci</a></div>
</section>
<form class="box" method="post" action="/accesso/account">
<h2>Cambia la tua password</h2>
<input type="hidden" name="csrf" value="{csrf(tok)}">
<input type="text" name="utente" value="{E(utente)}" autocomplete="username" hidden>
<label>Password attuale<input type="password" name="attuale" autocomplete="current-password" required maxlength="200"></label>
{campi_nuova_password()}
<button class="btn" type="submit">Cambia password</button>
</form>"""
    return pagina("Account", corpo)


def pagina_utenti(io: str, tok: str, q: dict) -> bytes:
    t = csrf(tok)
    utenti = leggi_utenti()
    aperte = SESSIONI.per_utente()
    attivita = SESSIONI.ultima_attivita()

    def azione(nome, az, testo, classe="sec", conferma=""):
        oc = f' onsubmit="return confirm(\'{E(conferma)}\')"' if conferma else ""
        return (f'<form method="post" action="/accesso/utenti"{oc}><input type="hidden" name="csrf" value="{t}">'
                f'<input type="hidden" name="azione" value="{az}"><input type="hidden" name="utente" value="{E(nome)}">'
                f'<button class="btn {classe} piccolo" type="submit">{testo}</button></form>')

    righe = []
    for nome, u in sorted(utenti.items()):
        n = aperte.get(nome, 0)
        sessioni = "nessun dispositivo collegato" if not n else ("1 dispositivo collegato" if n == 1 else f"{n} dispositivi collegati")
        bottoni = [azione(nome, "esci", "Scollega dispositivi")] if n else []
        if nome != io:
            bottoni.append(azione(nome, "sblocca", "Sblocca", "sec", f"Sbloccare {nome}? Potrà entrare di nuovo.")
                           if u.get("bloccato") else
                           azione(nome, "blocca", "Blocca", "ko", f"Bloccare {nome}? Non potrà più entrare e verrà "
                                  "scollegato subito; i suoi dati restano."))
        ultimo = max(u.get("ultimo_accesso") or 0, u.get("ultima_attivita") or 0, attivita.get(nome, 0))
        quando = time.strftime("%d/%m/%Y %H:%M", time.localtime(ultimo)) if ultimo else "mai"
        chi = "da " + E(u.get("bloccato_da", "?"))
        stato = (f'<span class="tag ko">bloccato</span> {chi} il '
                 f'{time.strftime("%d/%m/%Y %H:%M", time.localtime(u.get("bloccato_il") or 0))}'
                 if u.get("bloccato") else '<span class="tag">attivo</span>')
        if nome != io:
            bottoni.append(azione(nome, "admin", "Togli amministratore" if u.get("admin") else "Rendi amministratore"))
            bottoni.append(azione(nome, "rimuovi", "Rimuovi", "ko", f"Rimuovere l’utente {nome}?"))
        tu = " (tu)" if nome == io else ""
        righe.append(f"""<div class="utente">
<h3>{E(nome)}{tu}{' <span class="tag">amministratore</span>' if u.get("admin") else ''}</h3>
<p class="nota">Creato il {data(u.get("creato"))} · ultimo accesso: {quando} · {sessioni}</p>
<p class="nota">Stato: {stato}</p>
<div class="azioni">{"".join(bottoni)}</div>
<details><summary>Imposta una nuova password</summary>
<form method="post" action="/accesso/utenti"><input type="hidden" name="csrf" value="{t}">
<input type="hidden" name="azione" value="password"><input type="hidden" name="utente" value="{E(nome)}">
{campi_nuova_password(genera=True)}
<button class="btn piccolo" type="submit">Salva password</button></form></details>
</div>""")
    corpo = f"""{messaggio(q)}
<div class="azioni"><a class="btn sec piccolo" href="/accesso/account">← Account</a><a class="btn sec piccolo" href="/">Torna a Life OS</a></div>
<form class="box" method="post" action="/accesso/utenti">
<h2>Nuovo utente</h2>
<input type="hidden" name="csrf" value="{t}"><input type="hidden" name="azione" value="aggiungi">
<label>Nome utente<input type="text" name="utente" required maxlength="32" pattern="[a-z0-9][a-z0-9._\\-]{{0,31}}"
  autocapitalize="none" autocorrect="off" spellcheck="false" autocomplete="off" placeholder="es. mario.rossi"></label>
{campi_nuova_password(genera=True)}
<label class="ricorda"><input type="checkbox" name="admin" value="1">Amministratore (può gestire gli utenti)</label>
<button class="btn" type="submit">Crea utente</button>
<p class="nota">«Genera» crea una password casuale e te la mostra: copiala prima di salvare. Ogni utente ha i suoi dati, separati dagli altri.</p>
</form>
<section class="box">
<h2>Utenti ({len(utenti)})</h2>
{"".join(righe)}
</section>
{SCRIPT_GENERA}"""
    return pagina("Gestione utenti", corpo, largo=True)


# --- pagina e dati --------------------------------------------------------------

blocco_salvataggi = threading.Lock()


def file_salvataggio(utente: str) -> Path:
    assert NOME_VALIDO.fullmatch(utente)
    return SALVATAGGI / f"{utente}.json"


def leggi_salvataggio(utente: str) -> dict:
    d = leggi_json(file_salvataggio(utente), {})
    return d if isinstance(d, dict) else {}


def json_in_script(dati) -> str:
    return (json.dumps(dati, ensure_ascii=False, separators=(",", ":"))
            .replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def profilo_js(utente: str) -> bytes:
    """Lo script /api/profilo.js: il profilo dell'utente collegato, mai in cache."""
    u = leggi_utenti().get(utente, {})
    profilo = {"utente": utente, "admin": bool(u.get("admin")), "csrf": "lifeos", "dati": leggi_salvataggio(utente)}
    return f"window.LIFEOS_PROFILO={json_in_script(profilo)};\n".encode("utf-8")


_pagina = {"chiave": None, "corpo": b"", "etag": ""}
_pagina_blocco = threading.Lock()


def pagina_app() -> tuple[bytes, str]:
    """La pagina, uguale per tutti, con in testa lo script del profilo (prima dello script della pagina).
    Senza dati personali: il browser la tiene in cache e la riconvalida con l'ETag (304)."""
    st = PAGINA.stat()
    chiave = (st.st_mtime_ns, st.st_size)
    with _pagina_blocco:
        if _pagina["chiave"] != chiave:
            pagina = PAGINA.read_bytes()
            segno = b'<meta charset="utf-8">\n'
            i = pagina.find(segno)
            i = i + len(segno) if i >= 0 else pagina.lower().find(b"<head>") + len(b"<head>")
            corpo = pagina[:i] + b'<script src="/api/profilo.js"></script>\n' + pagina[i:]
            _pagina.update(chiave=chiave, corpo=corpo, etag='W/"' + hashlib.sha256(corpo).hexdigest()[:32] + '"')
        return _pagina["corpo"], _pagina["etag"]


def etag_coincide(intestazione: str | None, etag: str) -> bool:
    """If-None-Match, confronto debole. L'ETag è debole (W/) perché Cloudflare scarta quelli forti."""
    nudo = etag.removeprefix("W/").strip('"')
    for v in (intestazione or "").split(","):
        v = v.strip().removeprefix("W/").strip('"')
        if v == "*" or v == nudo or v.startswith(nudo + "-"):
            return True
    return False


def salva_dati(utente: str, pacco) -> str | None:
    """Unisce le modifiche ai dati dell'utente. Restituisce un errore, oppure None."""
    if not isinstance(pacco, dict) or len(pacco) > 50:
        return "formato"
    for k, v in pacco.items():
        if not CHIAVE_VALIDA.fullmatch(k):
            return "chiave"
        if v is not None and (not isinstance(v, str) or len(v) > LIMITE_VALORE):
            return "valore"
    with blocco_salvataggi:
        dati = leggi_salvataggio(utente)
        for k, v in pacco.items():
            if v is None:
                dati.pop(k, None)
            else:
                dati[k] = v
        if sum(len(k) + len(v) for k, v in dati.items()) > LIMITE_PROFILO:
            return "troppo"
        scrivi_json(file_salvataggio(utente), dati, 0o600)
    return None


# --- server ------------------------------------------------------------------------

class Gestore(BaseHTTPRequestHandler):
    server_version = "lifeos-accesso"
    sys_version = ""

    def log_message(self, fmt, *args):   # niente log per ogni richiesta (forward_auth ne fa tante)
        pass

    def cookie(self) -> str | None:
        for parte in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = parte.strip().partition("=")
            if k == COOKIE:
                return v
        return None

    def ip(self) -> str:
        return (self.headers.get("X-Real-IP") or "?").split(",")[0].strip()[:64]

    def rispondi(self, codice: int, corpo: bytes = b"", tipo="text/html; charset=utf-8", extra: dict | None = None,
                 cache: str = "no-store", senza_corpo: bool = False):
        self.send_response(codice)
        if not senza_corpo:
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", cache)
        if tipo.startswith("text/html"):
            self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            if isinstance(v, list):
                for x in v:
                    self.send_header(k, x)
            else:
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(corpo)

    def vai(self, dove: str, cookie: str | None = None):
        self.rispondi(303, extra={"Location": dove, **({"Set-Cookie": cookie} if cookie else {})})

    def collegato(self) -> tuple[str | None, str | None]:
        tok = self.cookie()
        return SESSIONI.valida(tok), tok

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        percorso = u.path.rstrip("/") or "/"
        if percorso == "/verifica":
            return self.verifica()
        if percorso in FILE_APP or ICONA.fullmatch(percorso):
            return self.file_app(percorso)
        if percorso in ("/", "/index.html"):
            utente, _ = self.collegato()
            if not utente:
                if SESSIONI.di_bloccato(self.cookie()):
                    return self.vai("/accesso/?sospeso=1")
                # con parametri, dopo il login si torna lì
                return self.vai("/accesso/?dopo=" + urllib.parse.quote(destinazione_sicura(self.path), safe="/")
                                if u.query else "/accesso/")
            corpo, etag = pagina_app()
            intest = {"ETag": etag}
            if etag_coincide(self.headers.get("If-None-Match"), etag):
                return self.rispondi(304, extra=intest, cache="private, no-cache", senza_corpo=True)
            return self.rispondi(200, corpo, extra=intest, cache="private, no-cache")
        if percorso == "/api/profilo.js":
            return self.api_profilo()
        if percorso == "/accesso":
            dopo = destinazione_sicura(q.get("dopo", ["/"])[0])
            if SESSIONI.valida(self.cookie()):
                return self.vai(dopo)
            return self.rispondi(200, pagina_login(MESSAGGI_ERR["sospeso"] if "sospeso" in q else "", dopo=dopo,
                                                   uscito="uscito" in q))
        if percorso == "/accesso/esci":
            utente, tok = self.collegato()
            if utente:
                segna_attivita(utente)
            SESSIONI.chiudi(tok)
            return self.vai("/accesso/?uscito=1", f"{COOKIE}=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax")
        if percorso in ("/accesso/account", "/accesso/utenti"):
            utente, tok = self.collegato()
            if not utente:
                return self.vai("/accesso/?dopo=" + urllib.parse.quote(percorso, safe="/"))
            admin = bool(leggi_utenti().get(utente, {}).get("admin"))
            if percorso == "/accesso/account":
                return self.rispondi(200, pagina_account(utente, admin, tok, q))
            if not admin:
                return self.vai("/accesso/account")
            return self.rispondi(200, pagina_utenti(utente, tok, q))
        self.rispondi(404, b"Non trovato", "text/plain; charset=utf-8")

    def verifica(self):
        utente = SESSIONI.valida(self.cookie())
        if utente:
            return self.rispondi(200, extra={"X-Utente": utente})
        uri = self.headers.get("X-Forwarded-Uri") or "/"
        metodo = self.headers.get("X-Forwarded-Method") or "GET"
        naviga = metodo == "GET" and ("text/html" in (self.headers.get("Accept") or "")
                                      or (self.headers.get("Sec-Fetch-Mode") or "") == "navigate")
        if naviga:
            return self.vai("/accesso/?dopo=" + urllib.parse.quote(destinazione_sicura(uri), safe="/"))
        self.rispondi(401, b"Accesso richiesto", "text/plain; charset=utf-8")

    def do_POST(self):
        percorso = urllib.parse.urlsplit(self.path).path.rstrip("/")
        if percorso == "/api/dati":
            return self.api_dati()
        if percorso not in ("/accesso", "/accesso/account", "/accesso/utenti"):
            return self.rispondi(404, b"Non trovato", "text/plain; charset=utf-8")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 8192:
            return self.rispondi(400, b"Richiesta non valida", "text/plain; charset=utf-8")
        f = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
        campo = lambda k, lim=200: f.get(k, [""])[0][:lim]
        if percorso == "/accesso":
            return self.login(campo)
        utente, tok = self.collegato()
        if not utente:
            return self.vai("/accesso/?dopo=" + urllib.parse.quote(percorso, safe="/"))
        if not hmac.compare_digest(campo("csrf", 64), csrf(tok)):
            return self.vai(percorso + "?e=scaduto")
        if percorso == "/accesso/account":
            return self.cambia_mia_password(utente, tok, campo)
        if not leggi_utenti().get(utente, {}).get("admin"):
            return self.vai("/accesso/account")
        return self.gestisci(utente, campo)

    def file_app(self, percorso):
        # Senza login: non contengono dati personali e il browser li chiede anche fuori dalla pagina.
        tipo = FILE_APP.get(percorso, "image/png")
        try:
            corpo = (PAGINA.parent / percorso.lstrip("/")).read_bytes()
        except OSError:
            return self.rispondi(404, b"Non trovato", "text/plain; charset=utf-8")
        self.rispondi(200, corpo, tipo, cache="no-cache")

    def api_profilo(self):
        utente, _ = self.collegato()
        # Lo script contiene i dati dell'utente: niente inclusione da altri siti (il cookie SameSite=Lax già non
        # parte da lì, ma lo controlliamo anche noi).
        if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
            return self.rispondi(403, b"Richiesta rifiutata", "text/plain; charset=utf-8")
        if not utente:
            dove = "/accesso/?sospeso=1" if SESSIONI.di_bloccato(self.cookie()) else "/accesso/"
            # 200 con un rinvio: uno script con 401 non verrebbe eseguito e la pagina partirebbe senza profilo.
            return self.rispondi(200, f"location.replace({json.dumps(dove)});\n".encode(), "text/javascript; charset=utf-8")
        self.rispondi(200, profilo_js(utente), "text/javascript; charset=utf-8",
                      extra={"X-Lifeos-Profilo": utente, "X-Content-Type-Options": "nosniff"})

    def api_dati(self):
        testo = "text/plain; charset=utf-8"
        utente, _ = self.collegato()
        if not utente:
            if SESSIONI.di_bloccato(self.cookie()):
                return self.rispondi(403, b"Account sospeso", testo)
            return self.rispondi(401, b"Accesso richiesto", testo)
        # Contro le richieste da altri siti: intestazione propria (che fuori dal sito richiede un preflight CORS,
        # mai concesso), JSON e origine uguale a quella del sito.
        origine = self.headers.get("Origin")
        if (self.headers.get("X-Csrf") != "lifeos"
                or not (self.headers.get("Content-Type") or "").startswith("application/json")
                or (origine is not None and origine != ORIGINE)
                or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin")):
            return self.rispondi(403, b"Richiesta rifiutata", testo)
        # La pagina dice per chi salva: se il browser ora è collegato con un altro utente (pagina rimasta
        # aperta mentre in un'altra scheda è entrato qualcun altro), niente salvataggio nell'account sbagliato.
        per = self.headers.get("X-Utente")
        if per is not None and per != utente:
            print(f"salvataggio rifiutato (pagina di {per[:32]!r}): utente={utente!r}", flush=True)
            return self.rispondi(409, b"Altro utente collegato", testo)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > LIMITE_RICHIESTA:
            return self.rispondi(413 if n > 0 else 400, b"Richiesta non valida", testo)
        try:
            pacco = json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            return self.rispondi(400, b"JSON non valido", testo)
        errore = salva_dati(utente, pacco)
        if errore:
            print(f"salvataggio rifiutato ({errore}): utente={utente!r}", flush=True)
            return self.rispondi(413 if errore == "troppo" else 400, errore.encode(), testo)
        self.rispondi(204)

    def login(self, campo):
        utente = campo("utente", 32).strip().lower()
        password = campo("password")
        dopo = destinazione_sicura(campo("dopo", 500))
        ricorda = campo("ricorda") == "1"
        chiavi = [f"u:{utente}", f"ip:{self.ip()}"]
        if LIMITE.bloccato(chiavi):
            print(f"accesso bloccato (troppi tentativi): utente={utente!r} ip={self.ip()}", flush=True)
            return self.rispondi(429, pagina_login(MESSAGGI_ERR["bloccato"], utente, dopo))
        u = leggi_utenti().get(utente)
        ok = controlla_password(password, u["hash"] if u else FALSA) and bool(u)
        if not ok:
            LIMITE.errore(chiavi)
            time.sleep(1)
            print(f"accesso rifiutato: utente={utente!r} ip={self.ip()}", flush=True)
            return self.rispondi(401, pagina_login("Utente o password non corretti.", utente, dopo))
        LIMITE.azzera(chiavi)
        if u.get("bloccato"):
            print(f"accesso rifiutato (account sospeso): utente={utente!r} ip={self.ip()}", flush=True)
            return self.rispondi(403, pagina_login(MESSAGGI_ERR["sospeso"], utente, dopo))
        with blocco_utenti:
            tutti = leggi_utenti()
            if utente in tutti:
                tutti[utente]["ultimo_accesso"] = int(time.time())
                salva_utenti(tutti)
        token = SESSIONI.crea(utente, u["versione"], ricorda)
        print(f"accesso riuscito: utente={utente!r} ip={self.ip()} ricorda={ricorda}", flush=True)
        self.vai(dopo, cookie_sessione(token, ricorda))

    def cambia_mia_password(self, utente, tok, campo):
        dove = "/accesso/account"
        chiavi = [f"u:{utente}", f"ip:{self.ip()}"]
        if LIMITE.bloccato(chiavi):
            return self.vai(dove + "?e=bloccato")
        nuova, ripeti = campo("nuova"), campo("ripeti")
        with blocco_utenti:
            utenti = leggi_utenti()
            u = utenti.get(utente)
            if not u or not controlla_password(campo("attuale"), u["hash"]):
                LIMITE.errore(chiavi)
                return self.vai(dove + "?e=attuale")
            if len(nuova) < 10:
                return self.vai(dove + "?e=corta")
            if nuova != ripeti:
                return self.vai(dove + "?e=diverse")
            u.update(hash=impronta(nuova), versione=secrets.token_hex(8))
            salva_utenti(utenti)
        ricorda = SESSIONI.ricorda(tok)
        SESSIONI.chiudi(tok)
        nuovo = SESSIONI.crea(utente, u["versione"], ricorda)
        print(f"password cambiata: utente={utente!r} ip={self.ip()}", flush=True)
        self.vai(dove + "?m=tua-password", cookie_sessione(nuovo, ricorda))

    def gestisci(self, io, campo):
        dove = "/accesso/utenti"
        az = campo("azione", 20)
        nome = campo("utente", 40).strip().lower()
        qn = "&u=" + urllib.parse.quote(nome)
        if not NOME_VALIDO.fullmatch(nome):
            return self.vai(dove + "?e=nome")
        with blocco_utenti:
            utenti = leggi_utenti()
            if az == "aggiungi":
                if nome in utenti:
                    return self.vai(dove + "?e=esiste" + qn)
                nuova, ripeti = campo("nuova"), campo("ripeti")
                if len(nuova) < 10:
                    return self.vai(dove + "?e=corta")
                if nuova != ripeti:
                    return self.vai(dove + "?e=diverse")
                utenti[nome] = {"hash": impronta(nuova), "versione": secrets.token_hex(8),
                                "creato": int(time.time()), "admin": campo("admin") == "1"}
                esito = "creato"
            elif nome not in utenti:
                return self.vai(dove + "?e=inesistente" + qn)
            elif az == "password":
                nuova, ripeti = campo("nuova"), campo("ripeti")
                if len(nuova) < 10:
                    return self.vai(dove + "?e=corta")
                if nuova != ripeti:
                    return self.vai(dove + "?e=diverse")
                if nome == io:   # per sé si usa la pagina Account, che chiede la password attuale
                    return self.vai(dove + "?e=te-stesso")
                utenti[nome].update(hash=impronta(nuova), versione=secrets.token_hex(8))
                esito = "password"
            elif az == "esci":
                if nome == io:
                    return self.vai(dove + "?e=te-stesso")
                utenti[nome]["versione"] = secrets.token_hex(8)
                esito = "esci"
            elif az == "rimuovi":
                if nome == io:
                    return self.vai(dove + "?e=te-stesso")
                del utenti[nome]
                esito = "rimosso"
            elif az in ("blocca", "sblocca"):
                if nome == io:
                    return self.vai(dove + "?e=te-stesso")
                u = utenti[nome]
                if az == "blocca":
                    u.update(bloccato=True, bloccato_da=io, bloccato_il=int(time.time()))
                else:
                    for c in ("bloccato", "bloccato_da", "bloccato_il"):
                        u.pop(c, None)
                    u["sbloccato_il"] = int(time.time())
                u["versione"] = secrets.token_hex(8)      # le sessioni di prima non tornano mai valide
                registra_blocco(io, az, nome, self.ip())
                esito = "bloccato" if az == "blocca" else "sbloccato"
            elif az == "admin":
                if nome == io:
                    return self.vai(dove + "?e=te-stesso")
                utenti[nome]["admin"] = not utenti[nome].get("admin")
                esito = "admin-si" if utenti[nome]["admin"] else "admin-no"
            else:
                return self.vai(dove)
            salva_utenti(utenti)
        print(f"gestione utenti: {io!r} -> {az} {nome!r} ip={self.ip()}", flush=True)
        self.vai(dove + "?m=" + esito + qn)


def cookie_sessione(token: str, ricorda: bool) -> str:
    durata = f"; Max-Age={DURATA_RICORDA}" if ricorda else ""
    return f"{COOKIE}={token}; Path=/; Secure; HttpOnly; SameSite=Lax{durata}"


REGISTRO_BLOCCHI = STATO.parent / "registro-blocchi.log"


def segna_attivita(utente: str | None) -> None:
    """Prima che una sessione venga chiusa: il suo ultimo uso resta scritto nell'utente."""
    with blocco_utenti:
        utenti = leggi_utenti()
        if utente in utenti:
            utenti[utente]["ultima_attivita"] = int(time.time())
            salva_utenti(utenti)


def registra_blocco(chi: str, azione: str, nome: str, ip: str) -> None:
    riga = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {chi} {azione} {nome} ip={ip}"
    print(f"registro blocchi: {riga}", flush=True)
    with open(REGISTRO_BLOCCHI, "a", encoding="utf-8") as f:
        f.write(riga + "\n")


# --- riga di comando -------------------------------------------------------------

def salva_utenti(utenti: dict) -> None:
    scrivi_json(UTENTI, {"utenti": utenti}, 0o600)


def chiedi_password() -> str:
    if not sys.stdin.isatty():
        sys.exit("Serve un terminale vero (es. una sessione SSH): la password non può essere letta da qui.")
    while True:
        p1 = getpass.getpass("Nuova password (almeno 10 caratteri): ")
        if len(p1) < 10:
            print("Troppo corta.")
            continue
        if p1 != getpass.getpass("Ripeti la password: "):
            print("Le due password non coincidono.")
            continue
        return p1


def comando(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    cmd, args = argv[0], argv[1:]
    utenti = leggi_utenti()
    if cmd == "elenco":
        for nome, u in sorted(utenti.items()):
            ruolo = ("\tamministratore" if u.get("admin") else "") + ("\tBLOCCATO" if u.get("bloccato") else "")
            print(f"{nome}\tcreato {data(u.get('creato'))}{ruolo}")
        return 0
    if cmd == "sessioni":
        ora = time.time()
        for s in sorted(leggi_json(STATO, {}).values(), key=lambda s: s["utente"]):
            if s["scade"] > ora:
                print(f"{s['utente']}\tentrato {time.strftime('%d/%m %H:%M', time.localtime(s['creata']))}"
                      f"\tultima attività {time.strftime('%d/%m %H:%M', time.localtime(s['vista']))}"
                      f"\tscade {time.strftime('%d/%m/%Y', time.localtime(s['scade']))}")
        return 0
    genera = cmd == "aggiungi" and "--genera" in args
    args = [a for a in args if a != "--genera"] if genera else args
    if len(args) != 1 or not NOME_VALIDO.fullmatch(args[0]):
        print("Indica un nome utente: lettere minuscole, numeri, punto, trattino (max 32).")
        return 1
    nome = args[0]
    if cmd == "aggiungi":
        if nome in utenti:
            print("Esiste già. Per cambiare la password: password", nome)
            return 1
        nuova = secrets.token_urlsafe(12) if genera else chiedi_password()
        utenti[nome] = {"hash": impronta(nuova), "versione": secrets.token_hex(8), "creato": int(time.time())}
        salva_utenti(utenti)
        print(f"Utente {nome} aggiunto." + (f" Password: {nuova}" if genera else ""))
    elif nome not in utenti:
        print("Utente inesistente.")
        return 1
    elif cmd == "password":
        utenti[nome].update(hash=impronta(chiedi_password()), versione=secrets.token_hex(8))
        salva_utenti(utenti)
        print(f"Password di {nome} cambiata; le sue sessioni aperte sono chiuse.")
    elif cmd == "rimuovi":
        del utenti[nome]
        salva_utenti(utenti)
        print(f"Utente {nome} rimosso; le sue sessioni aperte sono chiuse.")
    elif cmd == "esci-tutti":
        utenti[nome]["versione"] = secrets.token_hex(8)
        salva_utenti(utenti)
        print(f"Tutte le sessioni di {nome} sono chiuse.")
    elif cmd == "admin":
        utenti[nome]["admin"] = not utenti[nome].get("admin")
        salva_utenti(utenti)
        print(f"{nome} {'ora è' if utenti[nome]['admin'] else 'non è più'} amministratore.")
    else:
        print(__doc__)
        return 1
    return 0

if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(comando(sys.argv[1:]))
    srv = ThreadingHTTPServer((HOST, PORTA), Gestore)
    srv.daemon_threads = True
    print(f"lifeos-accesso in ascolto su {HOST}:{PORTA}", flush=True)
    srv.serve_forever()
