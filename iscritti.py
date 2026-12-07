"""Iscritti delle newsletter (EM, POCUS, NIV): l'elenco sta nel KV di Cloudflare, non su GitHub.

Prima di ogni invio si scarica l'elenco dal Worker (`GET /export`, con un token) e lo si unisce ai
destinatari fissi del secret DESTINATARI. Il log riporta solo i CONTEGGI, mai gli indirizzi: il log
viene caricato come artifact.

Variabili d'ambiente (le imposta il workflow):
  ISCRITTI_URL    indirizzo del Worker, per esempio https://newsletter-em.areacriticaprontosoccorso.workers.dev
  ISCRITTI_TOKEN  il secret EXPORT_TOKEN del Worker
Se non sono impostate l'iscrizione e' spenta: si usano solo i destinatari fissi, come prima.

Se sono impostate ma lo scarico fallisce (rete, token sbagliato) si scrive un ERROR (l'avviso per email
lo segnala) e si invia ai soli destinatari fissi: meglio una mail ai fissi che nessuna mail.
"""
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]{2,}$")
# Cloudflare rifiuta l'agente predefinito di urllib: se ne dichiara uno.
USER_AGENT = "Newsletter-Digest/1.0 (+https://github.com/areacriticaprontosoccorso)"


class IscrittiNonDisponibili(RuntimeError):
    pass


def _richiedi(url, token, percorso, tentativi, attesa, timeout):
    """GET `percorso` sul Worker con il token; ritorna il JSON. Riprova sugli errori di rete."""
    if not url or not token:
        raise IscrittiNonDisponibili("indirizzo o token del Worker mancanti")
    richiesta = urllib.request.Request(
        url.rstrip("/") + percorso,
        headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT, "Accept": "application/json"})
    ultimo = None
    for n in range(1, tentativi + 1):
        try:
            with urllib.request.urlopen(richiesta, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            ultimo = f"HTTP {e.code}"
            if e.code in (401, 403, 404):          # token o indirizzo sbagliati: riprovare non serve
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            ultimo = type(e).__name__
        if n < tentativi:
            log.warning(f"Iscritti: tentativo {n}/{tentativi} fallito ({ultimo})")
            time.sleep(attesa * n)
    raise IscrittiNonDisponibili(f"elenco non scaricato ({ultimo})")


def scarica_iscritti(url, token, tentativi=3, attesa=2.0, timeout=20):
    """Gli indirizzi iscritti (minuscoli, senza doppioni, solo quelli validi)."""
    dati = _richiedi(url, token, "/export", tentativi, attesa, timeout)
    emails = dati.get("emails") if isinstance(dati, dict) else None
    if not isinstance(emails, list):
        raise IscrittiNonDisponibili("risposta senza elenco")
    return _pulisci(emails)


def scarica_statistiche(url, token, tentativi=3, attesa=2.0, timeout=20):
    """Conteggi dal Worker (/stat), senza indirizzi: {"totale", "iscrizioni": {giorno: n}, "uscite": {giorno: n}}."""
    dati = _richiedi(url, token, "/stat", tentativi, attesa, timeout)
    if not isinstance(dati, dict) or not isinstance(dati.get("totale"), int):
        raise IscrittiNonDisponibili("risposta senza statistiche")
    return {"totale": dati["totale"], "iscrizioni": dati.get("iscrizioni") or {}, "uscite": dati.get("uscite") or {}}


def _pulisci(emails):
    viste, fuori = set(), []
    for e in emails:
        e = str(e).strip().lower()
        if EMAIL_RE.match(e) and e not in viste:
            viste.add(e)
            fuori.append(e)
    return fuori


def attivo(ambiente=None):
    """True se almeno una delle due variabili e' impostata: l'iscrizione privata e' collegata."""
    amb = os.environ if ambiente is None else ambiente
    return bool(amb.get("ISCRITTI_URL", "").strip() or amb.get("ISCRITTI_TOKEN", "").strip())


def destinatari_completi(fissi, ambiente=None):
    """Destinatari fissi + iscritti, senza doppioni (maiuscole ignorate), fissi per primi."""
    amb = os.environ if ambiente is None else ambiente
    url, token = amb.get("ISCRITTI_URL", "").strip(), amb.get("ISCRITTI_TOKEN", "").strip()
    fissi = list(fissi)
    if not attivo(amb):
        log.info(f"Destinatari: {len(fissi)} (iscrizione non attiva)")
        return fissi
    try:
        iscritti = scarica_iscritti(url, token)
    except IscrittiNonDisponibili as e:
        log.error(f"Iscritti non scaricati: {e}. Invio ai soli {len(fissi)} destinatari fissi")
        return fissi
    visti = {f.lower() for f in fissi}
    tutti = list(fissi)
    for e in iscritti:
        if e not in visti:
            visti.add(e)
            tutti.append(e)
    log.info(f"Destinatari: {len(tutti)} ({len(fissi)} fissi + {len(tutti) - len(fissi)} iscritti)")
    return tutti
