# Monitor restock PS5 a prezzo di listino

Ogni 5 minuti GitHub Actions controlla i negozi e ti manda un messaggio Telegram quando una PS5 torna disponibile **a prezzo di listino o meno**.

| Modello | Listino (dal 2 aprile 2026) |
|---|---|
| PS5 Pro | 899,99 € |
| PS5 con lettore | 649,99 € |
| PS5 Digital Edition | 599,99 € |

I bundle (console + giochi o 2 controller) vengono segnalati fino a listino + 100 €. Tutto è modificabile in `config.json`.

## Negozi monitorati

| Negozio | Stato |
|---|---|
| **PlayStation Store** (Sony) | ✅ catalogo "Bundle e console PS5" più i bundle elencati nelle pagine prodotto (oggi 24 prodotti: PS5, Digital, Pro, bundle con giochi o 2 DualSense, edizioni limitate); i prodotti nuovi vengono aggiunti da soli |
| **Unieuro** | ✅ categoria "Console Playstation 5" |
| MediaWorld | ❌ blocca le richieste dai server di GitHub (errore 403); da una connessione di casa funziona |
| **Euronics** | ✅ categoria "Console PS5" |
| Amazon.it | ❌ risponde con un CAPTCHA alle richieste automatiche: usa gli avvisi di [Keepa](https://keepa.com) |
| GameLife (ex GameStop Italia) | ❌ protetto da Cloudflare, blocca le richieste automatiche |

Sul negozio Sony la disponibilità si legge dal pulsante d'acquisto (prezzo = acquistabile, "Non disponibile per l'acquisto" = esaurita), perché il dato "InStock" della pagina è inaffidabile: risulta disponibile anche quando non lo è.

Le offerte dei **venditori marketplace** (terzi) vengono ignorate, perché oggi vendono le PS5 a prezzi da bagarino. Se vuoi vederle lo stesso, imposta `"includi_marketplace": true`.

## Setup (circa 10 minuti)

### 1. Crea il bot Telegram
1. Su Telegram cerca **@BotFather** (quello con la spunta blu), aprilo e premi **Avvia**.
2. Scrivi `/newbot`. Ti chiede un nome (es. `Monitor PS5`) e poi uno username che finisca con `bot` (es. `lollo_ps5_bot`).
3. BotFather ti risponde con un **token** (una riga tipo `7123456789:AAH...`). Copialo.
4. Cerca su Telegram il tuo bot (con lo username appena scelto), aprilo, premi **Avvia** e scrivigli "ciao".
5. Nel browser apri `https://api.telegram.org/bot<TOKEN>/getUpdates`, sostituendo `<TOKEN>` con il tuo token (senza le parentesi `< >`).
6. Nella pagina cerca `"chat":{"id":` e copia il numero che segue: è il tuo **chat id**. Se vedi solo `{"ok":true,"result":[]}`, scrivi un altro messaggio al bot e ricarica la pagina.

### 2. Crea il repository GitHub
1. Su github.com crea un nuovo repository, ad esempio `ps5-monitor`.
   - **Pubblico** è consigliato: i minuti di GitHub Actions sono illimitati e gratuiti. Nel codice non ci sono dati personali (token e chat id stanno nei Secrets, che restano privati).
   - Se lo fai **privato** hai 2.000 minuti al mese gratis: in quel caso cambia il cron in `.github/workflows/monitor.yml` a `*/30 * * * *` (ogni 30 minuti), altrimenti finisci i minuti in pochi giorni.
2. Carica i file da questa cartella:
   ```bash
   cd ~/Desktop/g
   git init -b main
   git add .
   git commit -m "Monitor restock PS5"
   git remote add origin https://github.com/<tuo-utente>/ps5-monitor.git
   git push -u origin main
   ```

### 3. Aggiungi i Secrets
Nel repository: **Settings → Secrets and variables → Actions → New repository secret**:
- `TELEGRAM_BOT_TOKEN`: il token del bot
- `TELEGRAM_CHAT_ID`: il tuo chat id

### 4. Avvia
Vai su **Actions → Monitor restock PS5 → Run workflow** per una prima prova manuale. Nel log vedi ogni console trovata con prezzo e stato. Da lì in poi parte da solo ogni 5 minuti.

## Cosa aspettarsi
- **Notifica di restock**: modello, negozio, prezzo, link diretto. Arriva una volta sola per ogni restock; se il prodotto si esaurisce e poi torna, ricevi una nuova notifica.
- **Avviso se un negozio non risponde** per 6 controlli di fila (sito cambiato o bloccato) e un altro quando torna a funzionare.
- GitHub non garantisce i 5 minuti esatti: nelle ore di punta i controlli possono ritardare di 5–15 minuti.
- Se il repository resta senza commit per 60 giorni, GitHub sospende i workflow pianificati. Lo script aggiorna `state.json` almeno ogni 20 giorni per evitarlo.

## Personalizzare
- **Prezzi**: `listini`, `tolleranza_euro`, `bundle.extra_massimo_euro` in `config.json`.
- **Aggiungere una pagina prodotto** di un altro negozio (funziona se il sito espone i dati schema.org):
  ```json
  {"tipo": "pagina_prodotto", "nome": "Negozio", "url": "https://...", "modello": "standard"}
  ```

## Provarlo sul Mac
```bash
DRY_RUN=1 python3 monitor.py
```
Se compare un errore `CERTIFICATE_VERIFY_FAILED`, usa:
```bash
SSL_CERT_FILE=/etc/ssl/cert.pem DRY_RUN=1 python3 monitor.py
```
