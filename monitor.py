#!/usr/bin/env python3
"""Monitor restock PS5 a prezzo di listino.

Legge i negozi elencati in config.json, trova le console PS5 disponibili a un
prezzo <= listino e manda una notifica Telegram quando ne compare una nuova.
Usa solo la libreria standard di Python.

Variabili d'ambiente:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID  -> se mancano, stampa e basta
  DRY_RUN=1                             -> non invia notifiche e non salva lo stato
"""

from __future__ import annotations

import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
STATE_PATH = ROOT / "state.json"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
# Dopo quante esecuzioni fallite di fila avvisare che una fonte non risponde.
FAILS_BEFORE_ALERT = 6
# Ogni quanti giorni aggiornare lo stato anche senza novità, così GitHub non
# disattiva il workflow pianificato per inattività (lo fa dopo 60 giorni).
HEARTBEAT_DAYS = 20


@dataclass
class Offer:
    shop: str
    title: str
    price: float | None
    available: bool
    url: str
    seller: str | None = None  # None = venduto dal negozio stesso
    model_hint: str | None = None


# --------------------------------------------------------------------------
# HTTP


def fetch(url: str, timeout: int = 25) -> str:
    return fetch_final(url, timeout)[0]


def fetch_final(url: str, timeout: int = 25) -> tuple[str, str]:
    """Scarica una pagina e restituisce (contenuto, URL finale dopo i redirect)."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language": "it-IT,it;q=0.9,en;q=0.5",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
        return data.decode("utf-8", errors="replace"), resp.geturl()


# --------------------------------------------------------------------------
# Parser per negozio


def parse_unieuro(html: str, base: str) -> list[Offer]:
    """Unieuro inserisce i risultati di ricerca nel blocco <script id="ng-state">."""
    m = re.search(r'<script id="ng-state" type="application/json">(.*?)</script>', html, re.S)
    if not m:
        raise ValueError("blocco ng-state non trovato (pagina cambiata o bloccata?)")
    state = json.loads(m.group(1))
    offers: list[Offer] = []
    found_results = False
    for key, value in state.items():
        if not key.startswith("algolia_") or not isinstance(value, dict):
            continue
        for result in value.get("results", []):
            hits = result.get("hits")
            if not isinstance(hits, list):
                continue
            found_results = True
            for hit in hits:
                if "productUrl_it" not in hit:
                    continue
                price = hit.get("discountedPrice") or hit.get("originalPrice")
                available = bool(hit.get("isAvailable")) and hit.get("stockLevelStatus") != "outOfStock"
                offers.append(
                    Offer(
                        shop="Unieuro",
                        title=hit.get("name") or hit.get("title_it") or "",
                        price=float(price) if price is not None else None,
                        available=available,
                        url="https://www.unieuro.it/online" + hit["productUrl_it"],
                    )
                )
    if not found_results:
        raise ValueError("risultati di ricerca non trovati in ng-state")
    return offers


def _js_object_to_json(text: str) -> str:
    return re.sub(r"(?<=[:\[,])undefined(?=[,\]}])", "null", text)


def parse_mediaworld(html: str, base: str) -> list[Offer]:
    """MediaWorld espone i prodotti nella cache Apollo di window.__PRELOADED_STATE__."""
    m = re.search(r"window\.__PRELOADED_STATE__\s*=\s*(\{.*?\});?\s*</script>", html, re.S)
    if not m:
        raise ValueError("__PRELOADED_STATE__ non trovato (pagina cambiata o bloccata?)")
    state = json.loads(_js_object_to_json(m.group(1)))

    def find_cache(node, depth=0):
        if isinstance(node, dict):
            if any(k.startswith("GraphqlProduct:") for k in node):
                return node
            if depth < 6:
                for v in node.values():
                    found = find_cache(v, depth + 1)
                    if found is not None:
                        return found
        return None

    cache = find_cache(state)
    if cache is None:
        raise ValueError("nessun prodotto nella pagina")

    prices: dict[str, dict] = {}
    for k, v in cache.items():
        if k.startswith("CofrPriceFeature:") and isinstance(v, dict):
            pid = str(v.get("id", "")).split(":")[-1]
            prices[pid] = v

    offers: list[Offer] = []
    for k, v in cache.items():
        if not k.startswith("GraphqlProduct:"):
            continue
        pid = str(v.get("id"))
        price_feat = prices.get(pid, {})
        status = cache.get(f"CofrOnlineStatusFeature:Media:it:{pid}", {})
        amount = (price_feat.get("price") or {}).get("amount")
        seller = None
        if price_feat.get("isProductOfTypeMarketplace"):
            seller = (price_feat.get("marketplaceSeller") or {}).get("sellerName") or "marketplace"
        offers.append(
            Offer(
                shop="MediaWorld",
                title=v.get("title") or "",
                price=float(amount) if amount is not None else None,
                available=bool(status.get("isAvailableAndBuyable")),
                url=urllib.parse.urljoin("https://www.mediaworld.it", v.get("url") or ""),
                seller=seller,
            )
        )
    return offers


def parse_euronics(html: str, base: str) -> list[Offer]:
    """Euronics: pagina di categoria, un riquadro "product-tile" per prodotto.

    La disponibilità online è nella classe availability-available /
    availability-not-available della riga "Acquisto online".
    """
    tiles = re.split(r'<div[^>]*class="[^"]*\bproduct-tile\b[^"]*"', html)[1:]
    if not tiles:
        raise ValueError("nessun prodotto nella pagina (pagina cambiata o bloccata?)")
    offers: list[Offer] = []
    seen: set[str] = set()
    for tile in tiles:
        name = re.search(r'class="tile-name">([^<]*)<', tile)
        link = re.search(r'class="link-pdp" href="([^"]+)"', tile)
        if not name or not link or link.group(1) in seen:
            continue
        seen.add(link.group(1))
        online = re.search(r'Acquisto online:\s*<span class="description availability-text\s*([\w-]*)', tile)
        available = bool(online) and online.group(1) == "availability-available"

        price = None
        shown = re.search(r'class="price-formatted">\s*(?:&euro;|€)\s*([\d.]+,\d{2})', tile)
        if shown:
            price = float(shown.group(1).replace(".", "").replace(",", "."))
        else:
            obj = re.search(r"data-obj='([^']*)'", tile)
            if obj:
                try:
                    price = float(json.loads(obj.group(1)).get("price"))
                except (ValueError, TypeError, json.JSONDecodeError):
                    pass
        offers.append(
            Offer(
                shop="Euronics",
                title=unescape(name.group(1)).strip(),
                price=price,
                available=available,
                url=urllib.parse.urljoin("https://www.euronics.it", link.group(1)),
            )
        )
    return offers


def parse_product_page(html: str, base: str, source: dict) -> list[Offer]:
    """Pagina prodotto generica: legge i dati schema.org (JSON-LD)."""
    found: list[dict] = []
    names: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            t = node.get("@type")
            types = t if isinstance(t, list) else [t]
            if "Product" in types and node.get("name"):
                names.append(str(node["name"]))
            if "Offer" in types or "AggregateOffer" in types:
                found.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for m in re.finditer(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", html, re.S):
        try:
            walk(json.loads(m.group(1)))
        except json.JSONDecodeError:
            continue
    if not found:
        raise ValueError("nessun dato schema.org Offer nella pagina (pagina bloccata o non supportata)")

    title = names[0] if names else source.get("nome", "")
    offers = []
    for o in found:
        price = o.get("price") or o.get("lowPrice")
        avail = str(o.get("availability", ""))
        seller = (o.get("seller") or {}).get("name") if isinstance(o.get("seller"), dict) else None
        offers.append(
            Offer(
                shop=source.get("nome", "Negozio"),
                title=title,
                price=float(str(price).replace(",", ".")) if price not in (None, "") else None,
                available=avail.endswith(("InStock", "LimitedAvailability", "OnlineOnly")),
                url=o.get("url") or base,
                seller=seller,
                model_hint=source.get("modello"),
            )
        )
    return offers


PS_REDIRECT = "https://www.playstation.com/api/pdp-redirect/?locale=it-it&id={pid}"
# Link a pagine prodotto PS5 trovati dentro le pagine Sony. Servono perché il
# catalogo generale non elenca tutto (es. Digital + 2 DualSense compare solo
# nella pagina della Digital).
PS_LINKS: set[str] = set()


def playstation_catalog(url: str) -> list[dict]:
    """Legge il catalogo "Bundle e console PS5" e restituisce una fonte per prodotto."""
    html = fetch(url)
    ids: list[str] = []
    for m in re.finditer(r"pdp-redirect/\?locale=it-it(?:&amp;|&|\\u0026)id=(PSD\d+-[A-Z0-9_]+-[A-Z0-9]+)", html):
        if m.group(1) not in ids:
            ids.append(m.group(1))
    if not ids:
        raise ValueError("nessun prodotto nel catalogo (pagina cambiata?)")
    return [{"tipo": "playstation", "nome": "PlayStation Store", "url": PS_REDIRECT.format(pid=pid)} for pid in ids]


def parse_playstation(html: str, base: str, source: dict) -> list[Offer]:
    """Negozio ufficiale Sony (playstation.com, ex PlayStation Direct).

    Attenzione: il campo stockLevelStatus e lo schema.org della pagina dicono
    "InStock" anche quando la console è esaurita. L'unico segnale affidabile è
    il pulsante d'acquisto: mostra il prezzo se si può comprare, altrimenti
    "Non disponibile per l'acquisto".
    """
    m = re.search(r'data-qa="mfeCtaMain#offer0#finalPrice"[^>]*>([^<]*)<', html)
    if not m:
        raise ValueError("pulsante d'acquisto non trovato (pagina cambiata?)")
    cta = unescape(m.group(1)).strip()

    title = ""
    for block in re.finditer(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", html, re.S):
        try:
            data = json.loads(block.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("@type") == "Product" and data.get("name"):
            title = data["name"]
            break
    if not title:
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
        title = re.sub(r"<[^>]+>", "", h1.group(1)).strip() if h1 else source.get("nome", "PlayStation")

    for path in re.findall(r"(/it-it/ps5/[a-z0-9-]+/product/[A-Za-z0-9_-]+/)", html):
        PS_LINKS.add("https://www.playstation.com" + path)

    price_match = re.search(r"€\s*([\d.]+,\d{2})", cta)
    # Due segnali devono concordare: il pulsante mostra il prezzo E la pagina
    # non contiene l'avviso "Scorte attualmente esaurite".
    sold_out_banner = "Scorte attualmente esaurite" in html
    available = bool(price_match) and "non disponibile" not in cta.lower() and not sold_out_banner
    print(f"      [PlayStation] pulsante={cta!r} avviso_esaurito={sold_out_banner}")
    price = float(price_match.group(1).replace(".", "").replace(",", ".")) if price_match else None
    return [
        Offer(
            shop="PlayStation Store",
            title=unescape(title),
            price=price if price is not None else source.get("prezzo"),
            available=available,
            url=base,
            model_hint=source.get("modello"),
        )
    ]


PARSERS = {
    "unieuro": parse_unieuro,
    "mediaworld": parse_mediaworld,
    "euronics": parse_euronics,
}
SOURCE_PARSERS = {
    "pagina_prodotto": parse_product_page,
    "playstation": parse_playstation,
}


# --------------------------------------------------------------------------
# Riconoscimento console e prezzo

ACCESSORY_PATTERN = re.compile(
    r"\b(portal|unit[àa] disco|lettore disco|supporto|stand|cover|custodia|cavo|cuffi\w*|"
    r"telecomando|ricarica|pouch|skin|adesiv\w*|volante|headset|dualsense edge|gamepad|"
    r"vr\s?2|ventola|caricatore|protezione|kit|nvme|m\.2|thumbstick|impugnatura|accessori\w*|"
    r"compatibile|joystick|tastiera|mouse|borsa|valigia)\b",
    re.I,
)
CONSOLE_PATTERN = re.compile(r"playstation\W*5|\bps5\b", re.I)
BUNDLE_PATTERN = re.compile(
    r"\+|\bbundle\b|\bpacchetto\b|\b2\s*(controller|dualsense)|fortnite|call of duty|ea sports|\bgioco\b", re.I
)


def classify(offer: Offer) -> tuple[str, bool] | None:
    """Restituisce (modello, è_bundle) o None se non è una console PS5."""
    title = offer.title.lower()
    if offer.model_hint:
        return offer.model_hint, bool(BUNDLE_PATTERN.search(title))
    if not CONSOLE_PATTERN.search(title):
        return None
    if ACCESSORY_PATTERN.search(title):
        return None
    if re.search(r"\bpro\b", title):
        model = "pro"
    elif re.search(r"digital|digitale|\bdigi\b", title):
        model = "digital"
    else:
        model = "standard"
    return model, bool(BUNDLE_PATTERN.search(title))


def evaluate(offer: Offer, cfg: dict) -> dict | None:
    """Se l'offerta è una console disponibile a prezzo di listino, restituisce i dettagli."""
    if not offer.available or offer.price is None:
        return None
    if offer.seller and not cfg.get("includi_marketplace", False):
        return None
    cls = classify(offer)
    if cls is None:
        return None
    model, is_bundle = cls
    listino = cfg["listini"].get(model)
    if listino is None:
        return None
    limit = listino + cfg.get("tolleranza_euro", 0)
    if is_bundle:
        if not cfg.get("bundle", {}).get("includi", True):
            return None
        limit += cfg.get("bundle", {}).get("extra_massimo_euro", 0)
    # Scarta accessori sfuggiti al filtro (prezzo troppo basso per una console).
    if offer.price < listino * 0.5 or offer.price > limit:
        return None
    return {"model": model, "bundle": is_bundle, "listino": listino}


# --------------------------------------------------------------------------
# Notifiche e stato

MODEL_NAMES = {"pro": "PS5 Pro", "standard": "PS5 (con lettore)", "digital": "PS5 Digital"}


TELEGRAM_HINTS = {
    401: "il token è sbagliato: ricopialo da @BotFather nel secret TELEGRAM_BOT_TOKEN.",
    404: "il token è sbagliato o incompleto: ricopialo da @BotFather nel secret TELEGRAM_BOT_TOKEN.",
    400: "il chat id è sbagliato, oppure non hai mai premuto Avvia nella chat del bot.",
    403: "hai bloccato il bot su Telegram: aprilo e premi Riavvia.",
}


def telegram_send(token: str, chat_id: str, text: str, html: bool = True) -> tuple[str, str]:
    """Invia un messaggio a Telegram, con nuovi tentativi se serve.

    Restituisce (esito, dettaglio). Esiti possibili:
      "ok"        -> Telegram ha confermato l'invio
      "forse"     -> richiesta arrivata ma risposta lenta: quasi certamente
                     consegnato, NON lo rimandiamo per evitare doppioni
      "rifiutato" -> Telegram ha risposto con un errore (token/chat id sbagliati...)
      "errore"    -> impossibile raggiungere Telegram dopo vari tentativi
    """
    params = {"chat_id": chat_id, "text": text, "disable_web_page_preview": "false"}
    if html:
        params["parse_mode"] = "HTML"
    body = urllib.parse.urlencode(params).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    last_error = ""
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=45) as r:
                r.read()
            return "ok", ""
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:  # troppe richieste / Telegram in difficoltà
                last_error = f"HTTP {e.code}"
            else:
                return "rifiutato", f"errore {e.code}: {TELEGRAM_HINTS.get(e.code, 'errore sconosciuto.')}"
        except urllib.error.URLError as e:
            # Connessione non riuscita: il messaggio non è partito, si può riprovare.
            last_error = str(e.reason)
        except (TimeoutError, OSError) as e:
            # La richiesta è arrivata ma la risposta tarda: Telegram di solito
            # consegna lo stesso. Riprovare creerebbe un messaggio doppio.
            return "forse", f"risposta di Telegram troppo lenta ({e})"
        time.sleep(5 * attempt)
    return "errore", last_error


def send_telegram(text: str) -> bool:
    """Invia una notifica. Restituisce True se è (quasi certamente) partita."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if os.environ.get("DRY_RUN") or not token or not chat_id:
        print("[notifica non inviata]\n" + text + "\n")
        return False
    esito, dettaglio = telegram_send(token, chat_id, text)
    if esito == "forse":
        print(f"Avviso Telegram: {dettaglio}; il messaggio quasi certamente è arrivato.", file=sys.stderr)
    elif esito != "ok":
        print(f"Errore invio Telegram ({esito}): {dettaglio}", file=sys.stderr)
    return esito in ("ok", "forse")


def test_notification() -> bool:
    """Manda un messaggio di prova e spiega cosa non va se fallisce."""
    print("=== Notifica di prova ===")
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    missing = [n for n, v in (("TELEGRAM_BOT_TOKEN", token), ("TELEGRAM_CHAT_ID", chat_id)) if not v]
    if missing:
        print(f"❌ Secret mancanti: {', '.join(missing)}.")
        print("   Aggiungili in Settings → Secrets and variables → Actions (i nomi devono essere identici).")
        return False
    esito, dettaglio = telegram_send(
        token, chat_id,
        "✅ Test riuscito! Il monitor PS5 è collegato: qui riceverai gli avvisi di restock.",
        html=False,
    )
    if esito == "ok":
        print("✅ Messaggio di prova inviato: controlla Telegram.")
        return True
    if esito == "forse":
        print(f"✅ Messaggio di prova inviato ({dettaglio}). Se su Telegram ti è arrivato, è tutto a posto.")
        return True
    if esito == "rifiutato":
        print(f"❌ Telegram ha rifiutato il messaggio ({dettaglio})")
    else:
        print(f"❌ Impossibile contattare Telegram dopo 3 tentativi: {dettaglio}")
    return False


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def format_alert(offer: Offer, info: dict) -> str:
    lines = [
        f"🟢 <b>{MODEL_NAMES[info['model']]} disponibile su {esc(offer.shop)}!</b>",
        f"{esc(offer.title)}",
        f"💶 <b>{offer.price:.2f} €</b> (listino {info['listino']:.2f} €)",
    ]
    if info["bundle"]:
        lines.append("📦 Bundle")
    if offer.seller:
        lines.append(f"⚠️ Venduto da terzi: {esc(offer.seller)}")
    lines.append(offer.url)
    return "\n".join(lines)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


CONFIRM_DELAY = 20  # secondi tra il primo "disponibile" e il controllo di conferma


def load_offers(source: dict) -> list[Offer]:
    html, final_url = fetch_final(source["url"])
    kind = source["tipo"]
    if kind == "playstation":
        source["pagina"] = final_url  # indirizzo vero del prodotto (dopo il redirect)
        return parse_playstation(html, final_url, source)
    if kind in SOURCE_PARSERS:
        return SOURCE_PARSERS[kind](html, source["url"], source)
    return PARSERS[kind](html, source["url"])


def confirm(source: dict, offer_url: str, cfg: dict) -> tuple[Offer, dict] | None:
    """Ricontrolla la fonte dopo qualche secondo: avvisa solo se è ancora disponibile."""
    time.sleep(CONFIRM_DELAY)
    try:
        offers = load_offers(source)
    except Exception as e:  # noqa: BLE001
        print(f"      conferma non riuscita ({e}): niente avviso per ora")
        return None
    for o in offers:
        if o.url == offer_url:
            info = evaluate(o, cfg)
            if info:
                return o, info
    print("      non confermato al secondo controllo: niente avviso")
    return None


def minutes_since(iso: str | None) -> int | None:
    if not iso:
        return None
    try:
        return int((datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() // 60)
    except ValueError:
        return None


def main() -> int:
    cfg = load_json(CONFIG_PATH, None)
    if cfg is None:
        print("config.json mancante o non valido", file=sys.stderr)
        return 1
    test_ok = True
    if os.environ.get("TEST_NOTIFICA", "").lower() == "true":
        test_ok = test_notification()
        print()

    state = load_json(STATE_PATH, {})
    old_state_text = json.dumps(state, sort_keys=True)
    alerted: dict = state.setdefault("in_stock", {})
    # Dimentica gli errori di fonti tolte dalla configurazione.
    configured = {s["url"] for s in cfg["fonti"]}
    failures: dict = {u: n for u, n in state.get("failures", {}).items() if u in configured}
    state["failures"] = failures

    current: dict[str, dict] = {}
    checked_sources = set()

    sources = list(cfg["fonti"])
    known_urls = {src["url"] for src in sources}
    ps_seen: set[str] = set()  # pagine Sony già controllate in questo giro
    for source in sources:  # la lista può allungarsi durante il giro (bundle scoperti)
        url = source["url"]
        kind = source["tipo"]
        if kind == "playstation" and url in ps_seen:
            continue
        try:
            if kind == "playstation_catalogo":
                products = [p for p in playstation_catalog(url) if p["url"] not in known_urls]
                known_urls.update(p["url"] for p in products)
                sources.extend(products)
                offers = []
            else:
                offers = load_offers(source)
        except Exception as e:  # noqa: BLE001
            n = failures.get(url, 0) + 1
            failures[url] = n
            print(f"✗ {source.get('nome', kind)}: {e} (errori di fila: {n})")
            if n == FAILS_BEFORE_ALERT:
                send_telegram(
                    f"⚠️ <b>{esc(source.get('nome', kind))}</b> non risponde da {n} controlli.\n"
                    f"Errore: {esc(str(e))[:200]}\n{url}"
                )
            continue

        if failures.get(url, 0) >= FAILS_BEFORE_ALERT:
            send_telegram(f"✅ <b>{esc(source.get('nome', kind))}</b> di nuovo raggiungibile.")
        failures.pop(url, None)
        checked_sources.add(url)
        if kind == "playstation":
            ps_seen.add(source.get("pagina", url))
            for link in sorted(PS_LINKS - ps_seen - known_urls):
                known_urls.add(link)
                sources.append({"tipo": "playstation", "nome": "PlayStation Store", "url": link})

        consoles = [o for o in offers if classify(o)]
        if kind == "playstation_catalogo":
            print(f"✓ Catalogo PlayStation Store: {len(products)} prodotti da controllare")
            continue
        print(f"✓ {source.get('nome', kind)}: {len(offers)} prodotti, {len(consoles)} console")
        for o in consoles:
            info = evaluate(o, cfg)
            status = "DISPONIBILE A LISTINO" if info else ("disponibile" if o.available else "esaurita")
            seller = f" [{o.seller}]" if o.seller else ""
            price = f"{o.price:.2f}€" if o.price is not None else "?"
            print(f"    {status:22} {price:>10}  {o.title[:70]}{seller}")
            if not info:
                continue
            if o.url in alerted:
                current[o.url] = alerted[o.url]  # già segnalata: mantieni l'orario d'inizio
                continue
            confirmed = confirm(source, o.url, cfg)
            if confirmed is None:
                continue
            o, info = confirmed
            print("      ✔ confermato al secondo controllo: invio l'avviso")
            send_telegram(format_alert(o, info))
            current[o.url] = {
                "title": o.title, "price": o.price, "shop": o.shop, "source": url,
                "since": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }

        time.sleep(1.5)  # non martellare i siti

    # Le offerte non più valide vengono dimenticate, così al prossimo restock
    # arriva una nuova notifica. Restano solo quelle di fonti che oggi non hanno
    # risposto (non sappiamo se siano ancora disponibili).
    still = {u: v for u, v in alerted.items() if v.get("source") not in checked_sources}
    for u, v in alerted.items():
        if v.get("source") in checked_sources and u not in current:
            mins = minutes_since(v.get("since"))
            if mins is None:
                durata = ""
            elif mins < 1:
                durata = " dopo meno di un minuto"
            else:
                durata = f" dopo circa {mins} minut{'o' if mins == 1 else 'i'}"
            send_telegram(f"🔴 <b>Di nuovo esaurita</b>{durata}: {esc(v.get('title', ''))} su {esc(v.get('shop', ''))}.")
    still.update(current)
    state["in_stock"] = still

    now = datetime.now(timezone.utc)
    last_beat = state.get("heartbeat")
    if not last_beat or (now - datetime.fromisoformat(last_beat)).days >= HEARTBEAT_DAYS:
        state["heartbeat"] = now.isoformat(timespec="seconds")

    if not os.environ.get("DRY_RUN") and json.dumps(state, sort_keys=True) != old_state_text:
        STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    # Se la prova è fallita l'esecuzione diventa rossa, così si vede subito.
    return 0 if test_ok else 1


if __name__ == "__main__":
    sys.exit(main())
