"""Porta nel KV gli indirizzi che ricevono gia' la newsletter.

Si lancia SUL TUO COMPUTER, mai nel workflow, e il file prodotto non va mai su GitHub (e' nel .gitignore).

  1. Dai gli indirizzi in uno di questi modi:
       - subscribers.json (POCUS e NIV): le date di iscrizione si conservano;
       - un file di testo, uno per riga o separati da virgola (per EM, il valore del secret DESTINATARI);
       - nessun file: si legge la variabile d'ambiente DESTINATARI.
  2. python worker/prepara_import.py subscribers.json        ->  scrive kv-bulk.json
  3. cd worker && npx wrangler kv bulk put ../kv-bulk.json --binding SUBSCRIBERS --remote
  4. Cancella iscritti.txt e kv-bulk.json.

Stampa solo i conteggi, mai gli indirizzi.
"""
import json
import os
import re
import sys
from datetime import datetime, timezone

EMAIL_RE = re.compile(r"^[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]{2,}$")
PREFISSO = "e:"


def leggi_json(testo):
    """subscribers.json: [{"email": ..., "subscribed_at": ...}, ...] -> ([(email, data)], scartati)."""
    viste, ok, scartati = set(), [], 0
    for s in json.loads(testo):
        e = str((s or {}).get("email", "")).strip().lower()
        if not EMAIL_RE.match(e):
            scartati += 1
            continue
        if e not in viste:
            viste.add(e)
            ok.append((e, s.get("subscribed_at") or None))
    return ok, scartati


def leggi(testo):
    voci = re.split(r"[,;\n\r\t ]+", testo)
    viste, ok, scartati = set(), [], 0
    for v in voci:
        v = v.strip().lower()
        if not v:
            continue
        if not EMAIL_RE.match(v):
            scartati += 1
            continue
        if v not in viste:
            viste.add(v)
            ok.append(v)
    return ok, scartati


def righe_kv(emails, adesso=None):
    """`emails`: indirizzi, oppure coppie (indirizzo, data di iscrizione) che conservano la data."""
    t0 = (adesso or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    righe = []
    for voce in emails:
        e, t = voce if isinstance(voce, tuple) else (voce, None)
        righe.append({"key": PREFISSO + e, "value": "1", "metadata": {"t": t or t0}})
    return righe


def main(argv):
    if len(argv) > 1:
        with open(argv[1], encoding="utf-8") as f:
            testo = f.read()
    else:
        testo = os.environ.get("DESTINATARI", "")
    if testo.lstrip().startswith("["):
        emails, scartati = leggi_json(testo)
    else:
        emails, scartati = leggi(testo)
    if not emails:
        print("Nessun indirizzo valido: niente da importare.")
        return 1
    with open("kv-bulk.json", "w", encoding="utf-8") as f:
        json.dump(righe_kv(emails), f)
    print(f"{len(emails)} indirizzi pronti in kv-bulk.json ({scartati} voci scartate perche' non valide).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
