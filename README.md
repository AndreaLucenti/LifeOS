# Life OS

Dashboard personale per gestire e migliorare la propria vita: Oggi (acqua, sonno, movimento, abitudini, lettura, serie, una riga al giorno, Svuota la testa), Settimana (agenda trascinabile), Finanze, Obiettivi dell'anno, Ruota della vita, Mappe mentali, Note.

È un'unica pagina statica: `index.html`, senza build e senza dipendenze.

## Pubblicarla sul tuo server

Copia `index.html` in una cartella servita dal web server, per esempio:

```bash
git clone https://github.com/<utente>/LifeOS.git /var/www/lifeos
```

Esempio con nginx:

```nginx
server {
    listen 80;
    server_name lifeos.example.com;
    root /var/www/lifeos;
    index index.html;
}
```

Per aggiornarla: `cd /var/www/lifeos && git pull`.

## Dove finiscono i dati

- **Dentro claude.ai** la pagina salva sul tuo account Claude (sincronizzato tra dispositivi). Lì funzionano anche il tasto *Ordina* (Claude) e l'installazione come app desktop.
- **Sul tuo server** quelle funzioni non ci sono: i dati restano nel `localStorage` del browser che usi. *Ordina* mette ogni riga nella lista così com'è. Il backup in **Io → Copia backup (JSON)** copia tutti i dati.
