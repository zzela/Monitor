# Monitor restock PS5 – negozi di elettronica

Controlla circa ogni minuto i negozi di elettronica italiani e ti manda un messaggio Telegram quando una PS5 torna disponibile **a prezzo di listino o meno**.

Il negozio ufficiale Sony (playstation.com) **non** è incluso qui: ha bisogno di un monitor dedicato, separato da questo.

| Modello | Listino (dal 2 aprile 2026) |
|---|---|
| PS5 Pro | 899,99 € |
| PS5 con lettore | 649,99 € |
| PS5 Digital Edition | 599,99 € |

I bundle (console + giochi o 2 controller) vengono segnalati fino a listino + 100 €. Tutto è modificabile in `config.json`.

## Negozi monitorati

| Negozio | Stato |
|---|---|
| **Unieuro** | ✅ ricerca "playstation 5 console" (stessi prodotti della categoria console) |
| **Euronics** | ✅ categoria "Console PS5" (tutti i prodotti, bundle compresi) |
| MediaWorld | ❌ blocca le richieste dai server di GitHub (errore 403); da una connessione di casa funziona |
| Amazon.it | ❌ risponde con un CAPTCHA alle richieste automatiche: usa gli avvisi di [Keepa](https://keepa.com) |
| GameLife (ex GameStop Italia) | ❌ protetto da Cloudflare, blocca le richieste automatiche |

Le offerte dei **venditori marketplace** (terzi) vengono ignorate, perché oggi vendono le PS5 a prezzi da bagarino. Se vuoi vederle lo stesso, imposta `"includi_marketplace": true`.

## Come funziona

- Ogni esecuzione di GitHub Actions resta accesa circa 5 ore e 40 minuti e fa un giro di controlli **circa ogni minuto**. Prima di chiudersi avvia da sola l'esecuzione successiva.
- Quando un prodotto risulta disponibile a listino, il monitor **ricontrolla dopo 10 secondi** e avvisa solo se è ancora disponibile (filtra i falsi allarmi momentanei).
- **🟢 Avviso di restock**: modello, negozio, prezzo e link diretto. Arriva una sola volta per ogni restock.
- **🔴 Di nuovo esaurita**: arriva quando il prodotto torna esaurito, con la durata del restock.
- **⚠️ Negozio non risponde**: dopo 6 controlli falliti di fila; un altro messaggio quando torna a funzionare.

## Setup

### 1. Crea il bot Telegram
1. Su Telegram cerca **@BotFather** (quello con la spunta blu), aprilo e premi **Avvia**.
2. Scrivi `/newbot`. Ti chiede un nome (es. `Monitor PS5`) e poi uno username che finisca con `bot` (es. `lollo_ps5_bot`).
3. BotFather ti risponde con un **token** (una riga tipo `7123456789:AAH...`). Copialo.
4. Cerca su Telegram il tuo bot, aprilo, premi **Avvia** e scrivigli "ciao".
5. Nel browser apri `https://api.telegram.org/bot<TOKEN>/getUpdates`, sostituendo `<TOKEN>` con il tuo token (senza `< >`).
6. Cerca `"chat":{"id":` e copia il numero che segue: è il tuo **chat id**. Se vedi solo `{"ok":true,"result":[]}`, scrivi un altro messaggio al bot e ricarica la pagina.

### 2. Crea il repository GitHub
1. Su github.com crea un nuovo repository **pubblico** (con un repository pubblico i minuti di GitHub Actions sono gratuiti e illimitati; token e chat id stanno nei Secrets, che restano privati).
2. Carica i file con **Add file → Upload files**: `monitor.py`, `config.json`, `README.md`.
3. Il file del workflow va creato a mano (le cartelle che iniziano con il punto non si caricano trascinando): **Add file → Create new file**, nome `.github/workflows/monitor.yml`, incolla il contenuto del file e premi **Commit changes**.

### 3. Aggiungi i Secrets
**Settings → Secrets and variables → Actions → New repository secret**:
- `TELEGRAM_BOT_TOKEN`: il token del bot
- `TELEGRAM_CHAT_ID`: il tuo chat id

### 4. Avvia
**Actions → Monitor restock PS5 → Run workflow**. Spunta **"Invia una notifica di prova su Telegram"** per verificare che i messaggi arrivino. Da lì in poi la catena di esecuzioni va avanti da sola.

## Personalizzare (`config.json`)
- **Prezzi**: `listini`, `tolleranza_euro`, `bundle.extra_massimo_euro`.
- **Escludere prodotti**: aggiungi parole in `escludi_titoli` (es. `["edizione limitata"]`); i prodotti il cui nome le contiene non vengono segnalati.
- **Aggiungere una pagina prodotto** di un altro negozio (funziona se il sito espone i dati schema.org):
  ```json
  {"tipo": "pagina_prodotto", "nome": "Negozio", "url": "https://...", "modello": "standard"}
  ```

## Provarlo sul Mac
```bash
SSL_CERT_FILE=/etc/ssl/cert.pem DRY_RUN=1 python3 monitor.py
```
