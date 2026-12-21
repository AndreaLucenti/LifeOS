# Life OS

Dashboard personale per gestire e migliorare la propria vita: Oggi (acqua, sonno, movimento, abitudini, lettura, serie, una riga al giorno, Svuota la testa), Settimana (agenda trascinabile), Finanze, Obiettivi dell'anno, Ruota della vita, Mappe mentali, Note.

La pagina è un solo file, `index.html`, senza build e senza dipendenze.

## Sul server, con login e dati per utente

Come per Abisso di Brace: un piccolo servizio Python (`server/accesso.py`, solo libreria standard) fa il login,
serve la pagina e salva i dati di ogni utente sul server. Installazione, percorsi e contratto con la pagina:
[`docs/server.md`](docs/server.md).

- I dati stanno sul server: telefono e PC vedono gli stessi, entrando con lo stesso utente.
- Senza login non si vede nulla; ogni utente ha i suoi dati.
- Se la connessione cade, le modifiche restano nel browser e partono appena il server torna raggiungibile.

## Dentro claude.ai

La stessa pagina salva nel database dell'account Claude. Lì funzionano anche l'installazione come app desktop
e «Ordina» fatto da Claude.

## «Ordina» (Svuota la testa)

Una cosa per riga. Con Claude (dentro claude.ai) capisce frasi libere; sul server le ordina da sola e
capisce giorni (`oggi`, `domani`, `mar`, `venerdì`, `15/1`, `15 gennaio`), ore (`16:00`, `alle 9`, `7pm`) e
ripetizioni (`ogni lun mer ven`, `ogni giorno`). Le righe con giorno e ora vanno in agenda, le altre in lista.

## Backup

In **Io**: «Scarica backup» (sul server) o «Copia backup» salvano **tutti** i dati: impostazioni, ogni giorno,
agenda, finanze, obiettivi, mappe e note. «Ripristina backup» li ricarica da un file o dal testo incollato,
sostituendo solo gli elementi con lo stesso nome; subito dopo si può annullare.

## App installabile

Sul server Life OS si installa come app: icona sulla schermata Home o nel menu Start, finestra sua, e si apre anche
senza rete (le modifiche fatte offline partono quando torna la connessione). In **Io** c'è il tasto «Installa Life OS»
o, su iPhone, le istruzioni (Safari → Condividi → «Aggiungi alla schermata Home»).
