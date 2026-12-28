"""
NIV Weekly Digest — Newsletter insufficienza respiratoria acuta
Area Critica e Pronto Soccorso San Giovanni Bosco, Torino
Comando: python newsletter_NIV.py

Selezione a due stadi:
  1. filtro NIV stretto: solo articoli davvero sul supporto ventilatorio (può dare 0);
  2. se restano posizioni libere, si riempiono con articoli di medicina d'urgenza
     selezionati con i criteri di EM Weekly Digest (newsletter-ps).
Ogni articolo porta il campo "origine" ("niv" | "em"), usato per la sintesi
e per il badge in email e Telegram.
"""

import os
import re
import shutil
import tempfile
import pathlib
import json
import time
import html
import http.client
import logging
import smtplib
import subprocess
import sys
import urllib.request
import urllib.parse
import urllib.error
import xml.etree.ElementTree as ET
from email import encoders
from email.mime.audio import MIMEAudio
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from datetime import datetime, timedelta, timezone

import auguri_gif
import config as cfg
import corsi as avvisi
import instagram
import telegram_podcast
from quality import controlla_sintesi, salva_report

TUTTE_RIVISTE = [r for r in cfg.RIVISTE_NIV + cfg.RIVISTE
                if r.get("attiva", True) and r.get("fase", 0) <= cfg.FASE_RIVISTE]
QUALITA = {"raccolte": [], "sintesi": []}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(cfg.LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger("newsletter_niv")

_RE_ESCLUSI = [re.compile(p, re.IGNORECASE) for p in cfg.ESCLUSIONI_TITOLO]


def esc(s):
    """Escape per testo dinamico inserito nell'HTML (email e Telegram)."""
    return html.escape(str(s or ""), quote=True)


def escluso_per_titolo(titolo):
    """True se il titolo indica un tipo di pubblicazione da escludere.
    PubMed racchiude tra parentesi quadre i titoli tradotti da altre lingue."""
    t = (titolo or "").strip().lstrip("[").strip()
    return any(r.search(t) for r in _RE_ESCLUSI)


# Campi ammessi negli oggetti JSON restituiti dal modello (filtro e sintesi).
# Servono al recupero per oggetto: tenerli allineati con i prompt di config.py.
_CHIAVI_JSON = ("pmid", "sintesi", "rilevanza", "limite", "tipo",
                "tema", "categoria", "perche")
_K = "|".join(_CHIAVI_JSON)
_RE_INIZIO_OGGETTO = re.compile(r'\{\s*"(?:' + _K + r')"\s*:')
_RE_CAMPO = re.compile(r'(?:^|[{,]|(?<="))\s*"(' + _K + r')"\s*:\s*')


def _ripara_oggetto(blocco):
    """Ricostruisce un oggetto JSON le cui stringhe contengono virgolette doppie
    non escapate (es. un nome di trial tra virgolette). Il confine tra un campo e
    il successivo e' la chiave nota che segue, non la virgoletta."""
    corpo = blocco.strip()[1:-1]
    campi = list(_RE_CAMPO.finditer(corpo))
    if not campi:
        return None
    ob = {}
    for k, m in enumerate(campi):
        fine = campi[k + 1].start() if k + 1 < len(campi) else len(corpo)
        valore = corpo[m.end():fine].strip().rstrip(",").rstrip()
        try:
            if len(valore) >= 2 and valore[0] == '"' and valore[-1] == '"':
                interno = re.sub(r'(?<!\\)"', r'\\"', valore[1:-1])
                ob[m.group(1)] = json.loads('"' + interno + '"', strict=False)
            else:
                ob[m.group(1)] = json.loads(valore)
        except ValueError:
            return None
    return ob


def _recupera_oggetti(t):
    """Recupero per oggetto da un array JSON non valido. Gli oggetti troncati
    (risposta tagliata da max_tokens) vengono scartati: l'articolo mancante
    verra' rifatto dal fallback singolo, gli altri si salvano."""
    inizi = [m.start() for m in _RE_INIZIO_OGGETTO.finditer(t)]
    oggetti = []
    for i, a in enumerate(inizi):
        b = inizi[i + 1] if i + 1 < len(inizi) else len(t)
        blocco = re.sub(r'[\s,\]]+$', '', t[a:b])
        if not blocco.endswith("}"):
            continue
        try:
            oggetti.append(json.loads(blocco, strict=False))
        except ValueError:
            ob = _ripara_oggetto(blocco)
            if ob:
                oggetti.append(ob)
    return oggetti


def _estrai_json_array(testo):
    """Estrae il primo array JSON dalla risposta, tollerando i fence markdown.
    Se il JSON non e' valido (tipicamente virgolette doppie non escapate in un
    testo) non scarta l'intera risposta: logga il punto d'errore e recupera gli
    oggetti uno per uno, cosi' il fallback singolo scatta solo per quelli davvero
    irrecuperabili invece che per tutti."""
    t = re.sub(r"^```(?:json)?\s*", "", testo.strip())
    t = re.sub(r"\s*```$", "", t)
    inizio, fine = t.find("["), t.rfind("]")
    if inizio == -1:
        raise ValueError(f"Nessun array JSON nella risposta: {t[:200]}")
    candidato = t[inizio:fine + 1] if fine > inizio else t[inizio:]
    try:
        return json.loads(candidato)
    except json.JSONDecodeError as e:
        a = max(0, e.pos - 150)
        log.warning(
            f"JSON non valido ({e.msg}, posizione {e.pos} di {len(candidato)}): "
            f"...{candidato[a:e.pos + 150]!r}..."
        )
        recuperati = _recupera_oggetti(t[inizio:])
        if not recuperati:
            raise
        log.warning(f"    recuperati {len(recuperati)} oggetti dalla risposta non valida")
        return recuperati


def carica_destinatari():
    """Destinatario fisso + iscritti da subscribers.json.
    NB: il log riporta solo i CONTEGGI, mai gli indirizzi."""
    fisso = "francesco.panero@aslcittaditorino.it"
    try:
        sub_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "subscribers.json")
        with open(sub_path, encoding="utf-8") as f:
            subs = json.load(f)
        emails = [
            s["email"].strip()
            for s in subs
            if "@" in s.get("email", "") and " " not in s.get("email", "")
        ]
        if fisso not in emails:
            emails.insert(0, fisso)
        log.info(f"Destinatari caricati: {len(emails)}")
        return emails
    except Exception as e:
        log.error(f"Errore carica subscribers: {e} — uso solo destinatario fisso")
        return [fisso]


def numero_settimana():
    now = datetime.now()
    mesi = ["Gennaio","Febbraio","Marzo","Aprile","Maggio","Giugno",
            "Luglio","Agosto","Settembre","Ottobre","Novembre","Dicembre"]
    return {
        "settimana": now.isocalendar()[1],
        "anno":      now.year,
        "giorno":    now.day,
        "mese":      mesi[now.month - 1],
    }


def fetch_url(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": cfg.NCBI_TOOL})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:
            log.warning(f"Tentativo {attempt+1}/3 fallito: {e}")
            time.sleep(2 ** attempt)
    raise RuntimeError(f"Fetch fallito: {url}")


NS = {"dc": "http://purl.org/dc/elements/1.1/"}


def url_rss_pubmed(issn, limit=None):
    n = limit or 20
    return f"https://pubmed.ncbi.nlm.nih.gov/rss/journals/{issn}/?limit={n}&utm_campaign=journals"


def parse_pubdate(s):
    if not s:
        return None
    try:
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(s)
    except Exception:
        return None


def estrai_abstract(desc):
    if not desc:
        return ""
    t = re.sub(r"<[^>]+>", " ", desc)
    t = html.unescape(t)
    t = re.sub(r"PMID:\s*\d+.*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"DOI:\s*[\w./-]+", "", t, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", t).strip()[:2500]


def estrai_pmid(item):
    link_el = item.find("link")
    if link_el is not None and link_el.text:
        m = re.search(r"/(\d{7,9})/?", link_el.text)
        if m:
            return m.group(1)
    for ident in item.findall("dc:identifier", NS):
        if ident.text and ident.text.startswith("pmid:"):
            return ident.text.replace("pmid:", "").strip()
    return ""


def estrai_doi(item):
    for ident in item.findall("dc:identifier", NS):
        if ident.text and ident.text.startswith("doi:"):
            return ident.text.replace("doi:", "").strip()
    return ""


def estrai_autori(item):
    nomi = [c.text for c in item.findall("dc:creator", NS) if c.text]
    if not nomi:
        return ""
    if len(nomi) > 3:
        return ", ".join(nomi[:3]) + " et al."
    return ", ".join(nomi)


def fetch_feed(rivista):
    url = url_rss_pubmed(rivista["issn"], rivista.get("limit"))
    try:
        root = ET.fromstring(fetch_url(url))
    except Exception as e:
        log.error(f"  {rivista['nlmta']}: errore RSS {e}")
        QUALITA.setdefault("feed", []).append({"rivista": rivista['nlmta'], "stato": "errore"})
        return []

    # Un feed senza <item> arriva come HTTP 200 con XML valido: fetch_url non
    # solleva nulla e non ritenta. PubMed pero' restituisce feed vuoti anche in
    # modo transitorio (il 26/08/2026 quattro riviste consolidate insieme), per
    # cui vale un secondo tentativo prima di darla per persa.
    if not root.findall(".//item"):
        time.sleep(3)
        try:
            root = ET.fromstring(fetch_url(url))
            if root.findall(".//item"):
                log.info(f"  {rivista['nlmta']}: feed vuoto al primo tentativo, "
                         "recuperato al secondo")
        except Exception as e:
            log.warning(f"  {rivista['nlmta']}: secondo tentativo fallito ({e})")
    articoli, scartati = [], 0
    for item in root.findall(".//item"):
        titolo  = (item.findtext("title") or "").strip()
        link    = (item.findtext("link") or "").strip()
        desc    = item.findtext("description") or ""
        pubdate = parse_pubdate(item.findtext("pubDate"))
        pmid    = estrai_pmid(item)
        if not pmid or not titolo:
            continue
        # Pre-filtro deterministico: errata, lettere, editoriali, immagini.
        if escluso_per_titolo(titolo):
            scartati += 1
            continue
        articoli.append({
            "pmid":       pmid,
            "titolo":     titolo.rstrip("."),
            "autori":     estrai_autori(item),
            "rivista":    rivista["nome"],
            "nlmta":      rivista["nlmta"],
            "data":       pubdate.strftime("%Y %b %d") if pubdate else "",
            "pubdate_dt": pubdate,
            "doi":        estrai_doi(item),
            "abstract":   estrai_abstract(desc),
            "url":        link or f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "origine":    "",
            "fonti":      ["rss"],
        })
    if not articoli and not scartati:
        # Due cause possibili, e il messaggio non deve suggerirne una sola:
        # un ISSN errato (feed sempre vuoto) o un'indisponibilita' temporanea di
        # PubMed (feed vuoto solo oggi). Se la rivista ha prodotto articoli nelle
        # settimane precedenti, l'ISSN e' giusto e si tratta della seconda.
        log.error(
            f"  {rivista['nlmta']}: FEED VUOTO (ISSN {rivista['issn']}). "
            "Se la rivista funzionava nei run precedenti e' un'indisponibilita' "
            "temporanea di PubMed; se non ha mai prodotto articoli, verificare "
            "l'ISSN (per le riviste solo online provare l'eISSN)."
        )
    else:
        log.info(f"  {rivista['nlmta']}: {len(articoli)} articoli"
                 + (f" ({scartati} scartati per tipo)" if scartati else ""))
    QUALITA.setdefault("feed", []).append({"rivista": rivista['nlmta'],
        "stato": "ok" if root.findall('.//item') else "vuoto", "articoli": len(articoli)})
    return articoli


def cerca_pubmed(giorni):
    """ESearch per data di ingresso in PubMed; indipendente dalla data RSS.

    Include lavori appena indicizzati con data di pubblicazione precedente.
    Paginazione limitata e segnalazione esplicita di risultati incompleti.
    """
    pmids, totale = [], 0
    stato = {"giorni": giorni, "query": cfg.PUBMED_QUERY, "stato": "ok"}
    try:
        while True:
            campi = {"db": "pubmed", "term": cfg.PUBMED_QUERY, "retmode": "json",
                      "reldate": giorni, "datetype": "edat", "sort": "pub date",
                      "retstart": len(pmids),
                      "retmax": min(cfg.PUBMED_PAGE_SIZE, cfg.PUBMED_MAX_RECORDS - len(pmids)),
                      "tool": cfg.NCBI_TOOL}
            if cfg.NCBI_EMAIL:
                campi['email'] = cfg.NCBI_EMAIL
            risposta = json.loads(fetch_url(cfg.ESEARCH_URL + '?' + urllib.parse.urlencode(campi)))
            dati = risposta['esearchresult']
            if dati.get('error') or risposta.get('error'):
                raise ValueError('ESearch ha restituito un errore')
            totale = int(dati['count'])
            pagina = dati['idlist']
            if not isinstance(pagina, list) or any(not str(p).isdigit() for p in pagina):
                raise ValueError('PMID non validi')
            if not pagina:
                if len(pmids) < min(totale, cfg.PUBMED_MAX_RECORDS):
                    raise ValueError('Paginazione incompleta')
                break
            pmids.extend(str(p) for p in pagina)
            time.sleep(0.4)
            if len(pmids) >= min(totale, cfg.PUBMED_MAX_RECORDS):
                break
    except Exception as exc:
        stato.update(stato='errore', errore=str(exc))
        log.error('Ricerca tematica PubMed fallita: %s', exc)
    stato.update(totale=totale, recuperati=len(pmids), troncata=totale > cfg.PUBMED_MAX_RECORDS)
    QUALITA.setdefault('pubmed', []).append(stato)
    return [{"pmid": p, "titolo": "", "autori": "", "rivista": "", "nlmta": "",
             "data": "", "pubdate_dt": None, "doi": "", "abstract": "",
             "url": f"https://pubmed.ncbi.nlm.nih.gov/{p}/", "origine": "",
             "fonti": ["pubmed_tematica"]} for p in dict.fromkeys(pmids)]


def deduplica(articoli):
    unici = {}
    for art in articoli:
        if art['pmid'] not in unici:
            unici[art['pmid']] = art
        else:
            vecchio = unici[art['pmid']]
            vecchio['fonti'] = sorted(set(vecchio.get('fonti', [])) | set(art.get('fonti', [])))
    return list(unici.values())


def _parse_abstract(art_el):
    """Ricompone l'abstract, che PubMed espone spesso in sezioni etichettate."""
    parti = []
    for el in art_el.findall("./Abstract/AbstractText"):
        testo = "".join(el.itertext()).strip()
        if not testo:
            continue
        etichetta = (el.get("Label") or "").strip()
        parti.append(f"{etichetta}: {testo}" if etichetta else testo)
    return re.sub(r"\s+", " ", " ".join(parti)).strip()


def _efetch_lotto(pmids):
    """Una richiesta efetch per un lotto di PMID. Solleva se non riesce."""
    campi = {"db": "pubmed", "id": ",".join(pmids), "retmode": "xml",
             "tool": cfg.NCBI_TOOL}
    if cfg.NCBI_EMAIL:
        campi["email"] = cfg.NCBI_EMAIL
    req = urllib.request.Request(
        cfg.EFETCH_URL,
        data=urllib.parse.urlencode(campi).encode("utf-8"),
        headers={"User-Agent": f"{cfg.NCBI_TOOL} (PubMed digest)"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=cfg.EFETCH_TIMEOUT) as r:
        xml = r.read()

    dettagli = {}
    for art in ET.fromstring(xml).findall(".//PubmedArticle"):
        pmid_el = art.find("./MedlineCitation/PMID")
        art_el = art.find("./MedlineCitation/Article")
        if pmid_el is None or art_el is None or not pmid_el.text:
            continue
        tipi = [(t.text or "").strip()
                for t in art_el.findall("./PublicationTypeList/PublicationType")]
        dettagli[pmid_el.text.strip()] = {
            "abstract": _parse_abstract(art_el),
            "pubtypes": [t for t in tipi if t],
            "titolo": ''.join(art_el.find('ArticleTitle').itertext()).strip().rstrip('.')
                      if art_el.find('ArticleTitle') is not None else '',
            "rivista": art_el.findtext('./Journal/Title') or '',
            "nlmta": art.findtext('./MedlineCitation/MedlineJournalInfo/MedlineTA') or '',
            "doi": next((el.text.strip() for el in art.findall('./PubmedData/ArticleIdList/ArticleId')
                         if el.get('IdType') == 'doi' and el.text), ''),
            "autori": _autori_efetch(art_el),
            **_data_efetch(art, art_el),
        }
    return dettagli


def _autori_efetch(art_el):
    nomi = [(a.findtext('CollectiveName') or
             ' '.join(filter(None, [a.findtext('LastName'), a.findtext('Initials')])) )
            for a in art_el.findall('./AuthorList/Author')]
    nomi = [n for n in nomi if n]
    return ', '.join(nomi[:3]) + (' et al.' if len(nomi) > 3 else '')


def _data_efetch(art, art_el):
    el = art_el.find('./Journal/JournalIssue/PubDate')
    data = ' '.join(t.strip() for t in el.itertext() if t.strip()) if el is not None else ''
    # La data di ingresso esatta serve per ordinare i nuovi record tematici.
    ingresso = art.find('./PubmedData/History/PubMedPubDate[@PubStatus="entrez"]')
    dt = None
    if ingresso is not None:
        try:
            dt = datetime(*(int(ingresso.findtext(k)) for k in ('Year', 'Month', 'Day')),
                          tzinfo=timezone.utc)
        except (TypeError, ValueError):
            pass
    return {'data': data, 'pubdate_dt': dt}


def arricchisci_con_efetch(articoli):
    """Carica abstract, bibliografia e PublicationType canonici.
    Se EFetch fallisce i dati RSS restano disponibili per la selezione, ma
    l'articolo non può superare il controllo bibliografico prima dell'invio."""
    pmids = [a["pmid"] for a in articoli if a.get("pmid")]
    if not pmids:
        return articoli

    dettagli = {}
    for i in range(0, len(pmids), cfg.EFETCH_BATCH):
        lotto = pmids[i:i + cfg.EFETCH_BATCH]
        for tentativo in range(cfg.EFETCH_RETRY + 1):
            try:
                dettagli.update(_efetch_lotto(lotto))
                break
            except Exception as e:
                ultimo = tentativo == cfg.EFETCH_RETRY
                log.warning(f"efetch lotto {i // cfg.EFETCH_BATCH + 1} tentativo "
                            f"{tentativo + 1}/{cfg.EFETCH_RETRY + 1} fallito: {e}"
                            + ("" if ultimo else " - riprovo"))
                if ultimo:
                    log.error("efetch non disponibile: proseguo con i dati del feed RSS")
                else:
                    time.sleep(2 * (tentativo + 1))
        time.sleep(0.4)   # NCBI: max 3 richieste/secondo senza chiave API

    recuperati = 0
    for a in articoli:
        d = dettagli.get(a["pmid"])
        if not d:
            continue
        differenze = [k for k in ('titolo', 'doi', 'nlmta')
                      if a.get(k) and str(a[k]).casefold().rstrip('.') != str(d.get(k, '')).casefold().rstrip('.')]
        if len(a.get('abstract') or '') < cfg.ABSTRACT_MIN_CHARS <= len(d['abstract']):
            recuperati += 1
        # Il record canonico prevale sempre, anche con abstract più corto/assente.
        precedente_dt = a.get('pubdate_dt')
        a.update(d)
        if 'rss' in a.get('fonti', []) and precedente_dt:
            a['pubdate_dt'] = precedente_dt
        a['url'] = f"https://pubmed.ncbi.nlm.nih.gov/{a['pmid']}/"
        a['bibliografia_verificata'] = bool(d.get('titolo') and d.get('nlmta'))
        a['bibliografia_differenze_corrette'] = differenze

    log.info(f"efetch: dettagli per {len(dettagli)}/{len(pmids)} PMID, "
             f"{recuperati} articoli recuperati con abstract prima assente")
    return articoli


def escluso_per_pubtype(articolo):
    """(True, tipo) se un PublicationType è nella lista di esclusione."""
    for t in articolo.get("pubtypes") or []:
        if t in cfg.PUBTYPE_ESCLUSI:
            return True, t
    return False, ""


def forza_tipo_revisione(art):
    """Il badge delle sintesi di letteratura non si chiede al modello: si deduce
    dai PublicationType di PubMed, che sono esatti."""
    tipi = set(art.get("pubtypes") or [])
    if "Meta-Analysis" in tipi:
        return art
    if tipi & cfg.PUBTYPE_REVISIONE:
        if art.get("tipo") != "revisione":
            log.info(f"    PMID {art['pmid']}: tipo '{art.get('tipo') or 'vuoto'}' -> "
                     "'revisione' (imposto da PublicationType)")
        art["tipo"] = "revisione"
    return art


def raccogli_candidati(giorni=None):
    giorni = giorni or cfg.GIORNI_RICERCA
    log.info(f"RSS PubMed: ultimi {giorni}g su {len(TUTTE_RIVISTE)} riviste")
    cutoff = datetime.now(timezone.utc) - timedelta(days=giorni)
    tutti = []
    for r in TUTTE_RIVISTE:
        feed = fetch_feed(r)
        recenti = [a for a in feed if a["pubdate_dt"] and a["pubdate_dt"].astimezone(timezone.utc) >= cutoff]
        log.info(f"    -> {len(recenti)} ultimi {giorni}g")
        tutti.extend(recenti)
        time.sleep(0.3)
    n_rss = len(tutti)
    tematici = cerca_pubmed(giorni) if cfg.PUBMED_TEMATICA else []
    tutti.extend(tematici)
    unici = deduplica(tutti)

    # Abstract veri e PublicationType da E-utilities, prima di filtrare.
    unici = arricchisci_con_efetch(unici)

    candidati = []
    scartati_pubtype = scartati_titolo = scartati_abstract = 0
    for a in unici:
        # 1. PublicationType: criterio primario, etichette ufficiali di PubMed.
        escluso, tipo = escluso_per_pubtype(a)
        if escluso:
            scartati_pubtype += 1
            log.info(f"    [scarto/pubtype {tipo}] {a['titolo'][:80]}")
            continue
        # 2. Titolo: rete di sicurezza per i record su cui efetch non ha risposto.
        if escluso_per_titolo(a["titolo"]):
            scartati_titolo += 1
            log.info(f"    [scarto/titolo] {a['titolo'][:90]}")
            continue
        if not a["abstract"] or len(a["abstract"]) < cfg.ABSTRACT_MIN_CHARS:
            scartati_abstract += 1
            log.info(f"    [scarto/abstract {len(a['abstract'] or '')}c] {a['titolo'][:90]}")
            continue
        candidati.append(a)

    log.info(f"Unici {len(unici)} -> scartati {scartati_pubtype} per pubtype, "
             f"{scartati_titolo} per titolo, {scartati_abstract} per abstract "
             f"-> {len(candidati)} candidati")
    QUALITA['raccolte'].append({'giorni': giorni, 'rss_recenti': n_rss,
        'tematici': len(tematici), 'duplicati': len(tutti) - len(unici),
        'unici': len(unici), 'candidati': len(candidati),
        'scartati_pubtype': scartati_pubtype, 'scartati_titolo': scartati_titolo,
        'scartati_abstract': scartati_abstract,
        'bibliografia_non_verificata': sum(not a.get('bibliografia_verificata') for a in unici),
        'riviste': {r['nlmta']: sum(a['nlmta'] == r['nlmta'] for a in candidati) for r in TUTTE_RIVISTE}})
    return candidati


def corpo_claude(modello, max_tokens, messaggi, effort=None):
    """Corpo della richiesta per Sonnet 5.6: il ragionamento non si puo' spegnere (accetta solo
    "adaptive"; "disabled" e "between_tools" danno HTTP 400), si regola con output_config.effort.
    Ragionamento e risposta stanno nello stesso max_tokens, quindi il tetto ha un margine: si
    pagano solo i token usati davvero."""
    return {
        "model":         modello,
        "max_tokens":    min(int(max_tokens * 1.5) + 2000, MAX_TOKENS_TETTO),
        "thinking":      {"type": "adaptive"},
        "output_config": {"effort": effort or cfg.EFFORT_CLAUDE},
        "messages":      messaggi,
    }


def testo_risposta(data):
    """L'ultimo blocco di testo: la risposta puo' iniziare con blocchi "thinking"."""
    testi = [b.get("text", "") for b in data.get("content") or [] if b.get("type") == "text"]
    return next((t.strip() for t in reversed(testi) if t.strip()), "")


ATTESA_CLAUDE_S  = 120     # le chiamate durano 5-20 s (prove del 27/12/2026)
MAX_TOKENS_TETTO = 20000   # sotto la soglia oltre cui l'API chiede lo streaming


def chiama_claude(prompt, max_tokens=1500, system=None):
    # NB: NON passare "temperature" e NON far terminare la conversazione con un
    # turno "assistant" di prefill: questo modello rifiuta entrambi con HTTP 400.
    # Verificato il 03/08/2026 sui log di newsletter-ps. Il formato JSON resta
    # garantito dal prompt e da _estrai_json_array, che tollera i fence markdown.
    messaggi = [{"role": "user", "content": prompt}]
    corpo = corpo_claude(cfg.ANTHROPIC_MODEL, max_tokens, messaggi)
    if system:
        corpo["system"] = system
    payload = json.dumps(corpo).encode("utf-8")
    # Retry con backoff su rate-limit (429) e errori server transitori (5xx).
    ultimo_errore = None
    ritardi = 0
    for attempt in range(4):
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=payload,
            headers={
                "Content-Type":      "application/json",
                "x-api-key":         cfg.ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=ATTESA_CLAUDE_S) as r:
                data = json.loads(r.read().decode("utf-8"))
            uso = data.get("usage") or {}
            fine = data.get("stop_reason")
            log.info(f"Claude: {uso.get('input_tokens')} token in, "
                     f"{uso.get('output_tokens')} token out (stop: {fine})")
            if fine == "refusal":
                raise RuntimeError(f"Claude ha rifiutato la richiesta: {data.get('stop_details')}")
            testo = testo_risposta(data)
            if fine == "max_tokens" and corpo["max_tokens"] < MAX_TOKENS_TETTO:
                # ragionamento + risposta non sono stati nel tetto: una ripetizione al massimo
                log.warning(f"Anthropic API: risposta troncata a {corpo['max_tokens']} token, "
                            f"riprovo con max_tokens={MAX_TOKENS_TETTO}")
                corpo["max_tokens"] = MAX_TOKENS_TETTO
                payload = json.dumps(corpo).encode("utf-8")
                continue
            if not testo:
                raise RuntimeError(f"Nessun blocco di testo nella risposta API (stop_reason={fine})")
            return testo
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8")
            ultimo_errore = f"Anthropic API errore {e.code}: {body[:400]}"
            if e.code == 429 or 500 <= e.code < 600:
                attesa = 2 ** attempt
                log.warning(f"{ultimo_errore} — retry tra {attesa}s ({attempt+1}/4)")
                time.sleep(attesa)
                continue
            raise RuntimeError(ultimo_errore)
        except (urllib.error.URLError, TimeoutError, ConnectionError,
                http.client.HTTPException) as e:
            # anche la risposta che non arriva in tempo o si interrompe a meta': urllib
            # non le trasforma in URLError
            ultimo_errore = f"Anthropic API errore di rete: {e}"
            if isinstance(e, TimeoutError):
                # due attese piene al massimo, per non consumare il tempo del run
                ritardi += 1
                if ritardi >= 2:
                    break
            attesa = 2 ** attempt
            log.warning(f"{ultimo_errore} — retry tra {attesa}s ({attempt+1}/4)")
            time.sleep(attesa)
    raise RuntimeError(ultimo_errore or "Anthropic API: fallito dopo i retry")


# ═══════════════════════════════════════════════════════════════════════════════
# SELEZIONE
# ═══════════════════════════════════════════════════════════════════════════════

def _limita_candidati(candidati):
    """Tetto ai candidati inviati al modello: una lista troppo lunga peggiora la
    selezione, oltre ai costi."""
    if len(candidati) <= cfg.MAX_CANDIDATI_PROMPT:
        return candidati
    log.warning(
        f"{len(candidati)} candidati: ne invio al filtro i "
        f"{cfg.MAX_CANDIDATI_PROMPT} più recenti"
    )
    return sorted(
        candidati,
        key=lambda a: a["pubdate_dt"] or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )[:cfg.MAX_CANDIDATI_PROMPT]


def _blocchi_prompt(candidati):
    return "\n\n---\n\n".join(
        f"PMID: {a['pmid']}\n"
        f"RIVISTA: {a['rivista']} ({a['data']})\n"
        f"TIPO: {', '.join(a.get('pubtypes') or []) or 'non disponibile'}\n"
        f"TITOLO: {a['titolo']}\n"
        f"ABSTRACT: {a['abstract'][:cfg.ABSTRACT_MAX_FILTRO]}"
        for a in candidati
    )


def _filtro_json(candidati, prompt, system, n, max_per_tema=None, etichetta="",
                 max_collegati=None):
    """Esegue un filtro che risponde in JSON e restituisce (selezionati, riserva).
    max_collegati limita gli articoli di categoria "collegata" (ventilazione
    invasiva in continuità con la non invasiva): oltre il tetto finiscono in
    riserva, da cui si attinge solo se il digest resterebbe troppo corto.
    Solleva l'eccezione al chiamante se la chiamata API fallisce del tutto."""
    risposta = chiama_claude(
        prompt,
        max_tokens=cfg.MAX_TOKENS_FILTRO,
        system=system,
    )
    return _applica_voci(_estrai_json_array(risposta), candidati, n,
                         max_per_tema, etichetta, max_collegati)


def _applica_voci(voci, candidati, n, max_per_tema=None, etichetta="",
                  max_collegati=None):
    """Valida le voci del filtro contro i candidati e applica i tetti.
    Restituisce (selezionati, riserva)."""
    map_pmid = {a["pmid"]: a for a in candidati}
    selezionati, riserva, conteggio_temi = [], [], {}
    n_collegati = 0
    for voce in voci:
        if len(selezionati) >= n:
            break
        if not isinstance(voce, dict):
            continue
        pmid   = str(voce.get("pmid", "")).strip()
        tema   = (str(voce.get("tema", "")).strip().lower() or "n/d")
        perche = str(voce.get("perche", "")).strip()
        # Il PMID deve esistere tra i candidati: blocca le allucinazioni.
        if pmid not in map_pmid:
            log.warning(f"    [{etichetta}] PMID non tra i candidati, ignorato: {pmid!r}")
            continue
        if any(a["pmid"] == pmid for a in selezionati):
            continue
        if max_per_tema and conteggio_temi.get(tema, 0) >= max_per_tema:
            log.info(f"    [{etichetta}] {pmid} in riserva: tema '{tema}' già saturo")
            riserva.append(map_pmid[pmid])
            continue
        # Tetto agli articoli di ventilazione invasiva: senza, il digest scivola
        # sul paziente intubato in terapia intensiva, che non è il suo argomento.
        categoria = (str(voce.get("categoria", "")).strip().lower() or "non-invasiva")
        if categoria not in ("non-invasiva", "collegata"):
            categoria = "non-invasiva"
        if max_collegati is not None and categoria == "collegata":
            if n_collegati >= max_collegati:
                log.info(f"    [{etichetta}] {pmid} in riserva: già {n_collegati} "
                         "articoli di ventilazione invasiva collegata")
                riserva.append(map_pmid[pmid])
                continue
            n_collegati += 1
        conteggio_temi[tema] = conteggio_temi.get(tema, 0) + 1
        map_pmid[pmid]["categoria"] = categoria
        selezionati.append(map_pmid[pmid])
        log.info(f"    [{etichetta}] {pmid} — {tema} ({categoria}) — {perche}")
    return selezionati, riserva


def filtra_niv(candidati, n):
    """Stadio 1: articoli STRETTAMENTE pertinenti al supporto ventilatorio.
    Può restituire una lista vuota: è un esito legittimo, non un errore."""
    pool = _limita_candidati(candidati)
    prompt = cfg.PROMPT_FILTRO_NIV.format(n=n, articoli=_blocchi_prompt(pool))
    log.info(f"Filtro NIV stretto su {len(pool)} candidati -> max {n}")
    if cfg.DRY_RUN:
        # Senza questo elenco non e' possibile capire se un digest senza articoli
        # NIV dipenda da una settimana povera o da un filtro troppo severo.
        log.info("--- CANDIDATI SOTTOPOSTI AL FILTRO NIV ---")
        for a in pool:
            tipi = ", ".join(a.get("pubtypes") or []) or "tipo n/d"
            log.info(f"    {a['pmid']} [{a['rivista']}] ({tipi}) {a['titolo'][:100]}")
        log.info("--- FINE CANDIDATI ---")
    try:
        selezionati, _ = _filtro_json(
            pool, prompt, cfg.SYSTEM_FILTRO_NIV, n, etichetta="NIV",
            max_collegati=cfg.MAX_COLLEGATI,
        )
    except Exception as e:
        log.error(f"Filtro NIV fallito ({e})")
        return None  # None = filtro non eseguito, diverso da [] = nessun pertinente
    for a in selezionati:
        a["origine"] = "niv"
    n_coll = sum(1 for a in selezionati if a.get("categoria") == "collegata")
    log.info(f"Articoli NIV pertinenti: {len(selezionati)} "
             f"({len(selezionati) - n_coll} non invasiva, {n_coll} collegata)")
    return selezionati


def filtra_em(candidati, esclusi_pmid, n):
    """Stadio 2: articoli di medicina d'urgenza con i criteri di newsletter-ps,
    usati per riempire le posizioni lasciate libere dal filtro NIV.
    Restituisce (selezionati, riserva): la riserva sono gli articoli validi messi
    da parte dal vincolo di diversità, da usare solo per il riempimento minimo."""
    pool = _limita_candidati([a for a in candidati if a["pmid"] not in esclusi_pmid])
    if not pool:
        return [], []
    prompt = cfg.PROMPT_FILTRO_EM.format(n=n, articoli=_blocchi_prompt(pool))
    log.info(f"Filtro EM (criteri newsletter-ps) su {len(pool)} candidati -> max {n}")
    try:
        selezionati, riserva = _filtro_json(
            pool, prompt, cfg.SYSTEM_FILTRO_EM, n,
            max_per_tema=cfg.MAX_PER_TEMA, etichetta="EM",
        )
    except Exception as e:
        log.error(f"Filtro EM fallito ({e})")
        selezionati, riserva = [], []
    # Nessun riempimento per data qui: come in newsletter-ps, se gli articoli
    # davvero solidi sono meno di n si preferisce un digest più corto.
    for a in selezionati:
        a["origine"] = "em"
    log.info(f"Articoli EM sostitutivi: {len(selezionati)}")
    return selezionati, riserva


def filtra_misto(candidati, n):
    """Stadi NIV ed EM in UNA chiamata. Restituisce (niv, em, riserva) oppure None se
    il filtro non e' stato eseguito (None != ([], [], []): nessun pertinente e' un esito
    legittimo). Lo stadio A ha la precedenza; i tetti si applicano in codice. `riserva`:
    articoli EM in piu' (cfg.RISERVA_EM), usati se il controllo di qualita' esclude qualcuno."""
    pool = _limita_candidati(candidati)
    n_riserva = max(0, int(getattr(cfg, "RISERVA_EM", 0)))
    prompt = cfg.PROMPT_FILTRO_MISTO.format(n=n, riserva=n_riserva, articoli=_blocchi_prompt(pool))
    log.info(f"Filtro NIV+EM (una chiamata) su {len(pool)} candidati -> max {n}")
    if cfg.DRY_RUN:
        log.info("--- CANDIDATI SOTTOPOSTI AL FILTRO ---")
        for a in pool:
            tipi = ", ".join(a.get("pubtypes") or []) or "tipo n/d"
            log.info(f"    {a['pmid']} [{a['rivista']}] ({tipi}) {a['titolo'][:100]}")
        log.info("--- FINE CANDIDATI ---")
    try:
        risposta = chiama_claude(prompt, max_tokens=cfg.MAX_TOKENS_FILTRO_MISTO,
                                 system=cfg.SYSTEM_FILTRO_MISTO)
        voci = [v for v in _estrai_json_array(risposta) if isinstance(v, dict)]
    except Exception as e:
        log.error(f"Filtro NIV+EM fallito ({e})")
        return None
    stadio = lambda v: str(v.get("stadio", "A")).strip().upper()
    niv, _ = _applica_voci([v for v in voci if stadio(v) != "B"], pool, n,
                           etichetta="NIV", max_collegati=cfg.MAX_COLLEGATI)
    for a in niv:
        a["origine"] = "niv"
    gia = {a["pmid"] for a in niv}
    mancanti = n - len(niv)
    em, riserva = [], []
    if mancanti + n_riserva > 0:
        voci_b = [v for v in voci if stadio(v) == "B"
                  and str(v.get("pmid", "")).strip() not in gia]
        # i primi `mancanti` riempiono i posti liberi, gli altri restano in riserva
        em_tutti, _ = _applica_voci(voci_b, pool, mancanti + n_riserva,
                                    max_per_tema=cfg.MAX_PER_TEMA, etichetta="EM")
        for a in em_tutti:
            a["origine"] = "em"
        em, riserva = em_tutti[:mancanti], em_tutti[mancanti:]
    n_coll = sum(1 for a in niv if a.get("categoria") == "collegata")
    log.info(f"Articoli NIV pertinenti: {len(niv)} ({len(niv) - n_coll} non invasiva, "
             f"{n_coll} collegata); sostitutivi EM: {len(em)}; riserva EM: {len(riserva)}")
    return niv, em, riserva


def componi_selezione(candidati):
    """Restituisce (articoli, stato).
    stato = {"n_niv": int, "n_em": int, "filtro_ko": bool}"""
    n_tot = cfg.ARTICOLI_FINALI
    if cfg.INTEGRA_CON_EM:
        esito = filtra_misto(candidati, n_tot)
        if esito is None:
            log.error("Filtro non eseguito: nessun articolo selezionato, invio da annullare")
            return [], {"n_niv": 0, "n_em": 0, "filtro_ko": True}
        niv, em, riserva = esito
        articoli = niv + em
        if not articoli:
            log.warning("Nessun articolo validato dai filtri NIV/EM")
        return articoli, {"n_niv": len(niv), "n_em": len(em), "filtro_ko": False, "riserva": riserva}

    niv = filtra_niv(candidati, n_tot)

    if niv is None:
        # Il filtro non ha risposto: nessun ripiego sui piu' recenti. Un articolo
        # non vagliato non deve arrivare ai lettori; la selezione vuota annulla l'invio.
        log.error("Filtro NIV non eseguito: nessun articolo selezionato, invio da annullare")
        return [], {"n_niv": 0, "n_em": 0, "filtro_ko": True}

    # INTEGRA_CON_EM = False: il digest esce corto, solo con articoli NIV.
    if not niv:
        log.warning("Nessun articolo NIV validato dal filtro")
    return niv, {"n_niv": len(niv), "n_em": 0, "filtro_ko": False}


# ═══════════════════════════════════════════════════════════════════════════════
# SINTESI
# ═══════════════════════════════════════════════════════════════════════════════

def _voce_sintesi(voce):
    """Normalizza e valida un oggetto della risposta di sintesi.
    Restituisce (pmid, dati) oppure None se la voce è inutilizzabile."""
    if not isinstance(voce, dict):
        return None
    pmid = str(voce.get("pmid", "")).strip()
    if not pmid:
        return None
    # Il tipo alimenta un badge HTML: se il modello inventa un valore fuori
    # whitelist lo si azzera, così il badge semplicemente non compare.
    tipo = str(voce.get("tipo", "")).strip().lower()
    if tipo and tipo not in cfg.TIPI_ARTICOLO:
        log.warning(f"    PMID {pmid}: tipo '{tipo}' fuori whitelist, ignorato")
        tipo = ""
    return pmid, {
        "sintesi_it": str(voce.get("sintesi", "")).strip(),
        "rilevanza":  str(voce.get("rilevanza", "")).strip(),
        "limite":     str(voce.get("limite", "")).strip(),
        "tipo":       tipo,
    }


def _prompt_sintesi(origine):
    """Il taglio della sintesi segue l'origine dell'articolo: quelli NIV vengono
    letti in chiave ventilatoria, i sostitutivi in chiave di medicina d'urgenza."""
    if origine == "em":
        return cfg.PROMPT_SINTESI_MULTI_EM, cfg.PROMPT_SINTESI_EM, cfg.SYSTEM_SINTESI_EM
    return cfg.PROMPT_SINTESI_MULTI, cfg.PROMPT_SINTESI, cfg.SYSTEM_SINTESI_NIV


def sintetizza(art, correzioni=None):
    """Sintesi di un singolo articolo (fallback)."""
    _, prompt_singolo, system = _prompt_sintesi(art.get("origine"))
    prompt = prompt_singolo.format(
        pmid=art["pmid"],
        titolo=art["titolo"],
        autori=art["autori"],
        rivista=art["rivista"],
        data=art["data"],
        abstract=(art["abstract"][:cfg.ABSTRACT_MAX_SINTESI]
                  if art["abstract"] else "(non disponibile)"),
    )
    if correzioni:
        prompt += '\nLa sintesi precedente non ha superato la verifica. Rigenerala ' \
                  'da zero usando SOLO l’abstract, risolvendo questi problemi senza ' \
                  'inventare dati. Mantieni lo schema JSON e la lunghezza richiesta.\n' \
                  + json.dumps(correzioni, ensure_ascii=False)
        for campo in ('sintesi_it', 'rilevanza', 'limite', 'tipo'):
            art[campo] = ''
    try:
        r = chiama_claude(prompt, max_tokens=cfg.MAX_TOKENS_SINTESI_SINGOLA,
                          system=system)
        voci = _estrai_json_array(r)
        esito = _voce_sintesi(voci[0]) if voci else None
        if not esito or esito[0] != art['pmid'] or not esito[1]["sintesi_it"]:
            raise ValueError("risposta priva di sintesi utilizzabile")
        # Si usa sempre il PMID dell'articolo, non quello riportato dal modello.
        art.update(esito[1])
    except Exception as e:
        log.error(f"Sintesi fallita {art['pmid']}: {e}")
        art["sintesi_it"] = art.get("sintesi_it") or ""
        art["rilevanza"]  = art.get("rilevanza") or ""
        art["limite"]     = art.get("limite") or ""
        art["tipo"]       = art.get("tipo") or ""
    forza_tipo_revisione(art)
    return art


def _sintetizza_gruppo(articoli, origine):
    """Sintetizza in UNA chiamata tutti gli articoli indicati. Con origine "misto"
    NIV ed EM stanno nella stessa chiamata e ogni blocco porta il suo AMBITO."""
    if not articoli:
        return
    misto = origine == "misto"
    if misto:
        prompt_multi, system = cfg.PROMPT_SINTESI_MULTI_MISTO, cfg.SYSTEM_SINTESI_MISTO
    else:
        prompt_multi, _, system = _prompt_sintesi(origine)
    blocchi = [
        (f"AMBITO: {'EM' if a.get('origine') == 'em' else 'NIV'}\n" if misto else "") +
        f"PMID: {a['pmid']}\n"
        f"Titolo: {a['titolo']}\n"
        f"Autori: {a['autori']}\n"
        f"Rivista: {a['rivista']} ({a['data']})\n"
        f"Abstract: {a['abstract'][:cfg.ABSTRACT_MAX_SINTESI] if a['abstract'] else '(non disponibile)'}"
        for a in articoli
    ]
    prompt = prompt_multi.format(articoli="\n\n---\n\n".join(blocchi))
    log.info(f"Sintesi gruppo '{origine}': {len(articoli)} articoli in una chiamata")

    per_pmid = {}
    try:
        risposta = chiama_claude(
            prompt,
            max_tokens=cfg.MAX_TOKENS_SINTESI_MULTI,
            system=system,
        )
        for voce in _estrai_json_array(risposta):
            esito = _voce_sintesi(voce)
            if esito and esito[1]["sintesi_it"]:
                per_pmid[esito[0]] = esito[1]
    except Exception as e:
        log.error(f"Sintesi multipla '{origine}' fallita: {e}")

    for art in articoli:
        if art["pmid"] in per_pmid:
            art.update(per_pmid[art["pmid"]])
            forza_tipo_revisione(art)
        else:
            log.warning(f"PMID {art['pmid']} assente dalla sintesi multipla — fallback singolo")
            sintetizza(art)
            time.sleep(1)


def sintetizza_articoli(articoli):
    """UNA chiamata per tutti gli articoli, NIV ed EM insieme."""
    _sintetizza_gruppo(articoli, "misto" if any(a.get("origine") == "em" for a in articoli)
                       else "niv")
    return articoli


# ═══════════════════════════════════════════════════════════════════════════════
# RENDERING
# ═══════════════════════════════════════════════════════════════════════════════

def testo_nota(stato):
    """Nota sulla composizione del numero. None se il digest è tutto NIV."""
    n_niv, n_em = stato["n_niv"], stato["n_em"]
    if stato["filtro_ko"]:
        return ("Il filtro tematico non è stato disponibile in questa esecuzione: "
                "di seguito gli articoli più recenti delle riviste monitorate.")
    if n_em == 0:
        return None
    if n_niv == 0:
        return (f"Questa settimana la letteratura non ha prodotto articoli sul supporto "
                f"ventilatorio NON invasivo in acuto. Al loro posto {n_em} articoli di "
                f"medicina d'urgenza, "
                f"selezionati con i criteri di EM Weekly Digest: impatto sulla decisione "
                f"in Pronto Soccorso, applicabilità nel nostro contesto, qualità "
                f"metodologica, novità.")
    return (f"Articoli sul supporto ventilatorio non invasivo disponibili questa "
            f"settimana: {n_niv}. "
            f"Le altre {n_em} posizioni sono occupate da articoli di medicina d'urgenza, "
            f"selezionati con i criteri di EM Weekly Digest.")


def _badge_tipo_html(tipo):
    """Badge della classificazione dell'articolo (cambia-pratica, revisione...).
    Distinto dal badge di origine NIV/EM, che indica da quale filtro proviene."""
    meta = cfg.TIPI_ARTICOLO.get(tipo or "")
    if not meta:
        return ""
    return (f'<span style="font-family:monospace;font-size:9px;font-weight:700;'
            f'letter-spacing:1px;text-transform:uppercase;color:#ffffff;'
            f'background:{meta["colore"]};padding:2px 6px;border-radius:3px;'
            f'margin-left:8px;">{esc(meta["label"])}</span>')


def _limite_html(limite):
    """Riquadro del limite metodologico. Quando il modello restituisce la frase
    fissa non si stampa nulla: meglio l'assenza di una formula vuota."""
    testo = (limite or "").strip()
    if not testo or testo == cfg.LIMITE_NON_DESUMIBILE:
        return ""
    return (
        '<div style="font-family:Georgia,serif;font-size:12.5px;color:#6f6152;'
        'line-height:1.55;margin:0 0 12px;padding:9px 14px;background:#fbf9f4;'
        'border-left:3px solid #c9bda6;">'
        '<span style="font-family:monospace;font-size:9px;letter-spacing:1.5px;'
        'text-transform:uppercase;color:#a08c6b;">Limite</span><br/>'
        f'{esc(testo)}</div>'
    )


def _badge_html(origine):
    if origine == "em":
        return (f'<span style="font-family:monospace;font-size:9px;font-weight:700;'
                f'letter-spacing:1px;color:#ffffff;background:{cfg.COLOR_EM};'
                f'padding:2px 6px;border-radius:3px;">MED. URGENZA</span> ')
    return (f'<span style="font-family:monospace;font-size:9px;font-weight:700;'
            f'letter-spacing:1px;color:#ffffff;background:{cfg.COLOR_ACCENT};'
            f'padding:2px 6px;border-radius:3px;">NIV</span> ')


def salva_archivio(wl, pubblicati):
    """Gli articoli scelti (con sintesi) in un JSON per settimana: il workflow lo carica come
    artifact e ripubblica.py lo usa per rifare solo i Reel falliti, senza nuove chiamate a Claude.
    Mai bloccante."""
    if not cfg.ARCHIVIO_ABILITATO:
        return None
    try:
        os.makedirs(cfg.ARCHIVIO_DIR, exist_ok=True)
        nome = cfg.ARCHIVIO_FILE.format(settimana=str(wl["settimana"]).zfill(2), anno=wl["anno"])
        percorso = os.path.join(cfg.ARCHIVIO_DIR, nome)
        doc = {
            "settimana": wl["settimana"],
            "anno": wl["anno"],
            "wl": wl,
            "generato_utc": datetime.now(timezone.utc).isoformat(),
            "modello": cfg.ANTHROPIC_MODEL,
            "dry_run": cfg.DRY_RUN,
            "pubblicati": [{k: v for k, v in a.items() if not k.endswith("_dt")} for a in pubblicati],
        }
        with open(percorso, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2, default=str)
        log.info(f"Archivio scritto in {percorso}")
        return percorso
    except Exception as e:
        log.warning(f"Archivio non scritto: {e}")
        return None


def pubblica_instagram(articoli, wl, dry_run=False):
    """Instagram, mai bloccante: un carosello con le schede essenziali degli articoli e la
    locandina del corso NIV (ogni venerdi', a prescindere dalla frequenza di Telegram), e il
    Reel con le stesse diapositive. Le schede si generano solo se serve: in prova a vuoto, o con
    Instagram configurato."""
    try:
        if not getattr(cfg, "IG_ABILITATO", True):
            return None
        if not dry_run and not instagram.configurato(cfg):
            log.info("Instagram: non configurato (IG_USER_ID / FB_PAGE_ID / IG_PAGE_TOKEN) - salto")
            return None
        schede, parole = instagram.genera_schede(articoli, wl, cfg,
                                                 os.path.join(cfg.IG_DIR, "schede"))
        corsi_ig = avvisi.carica_corsi("niv", base_url=cfg.URL_RAW_REPO,
                                       ignora_frequenza=True, massimo=2)
        copertina = instagram.genera_copertina_iscrizione(
            cfg, os.path.join(cfg.IG_DIR, "schede", "copertina-iscrizione.png"),
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html"))
        voci = instagram.assembla(copertina, schede, corsi_ig, getattr(cfg, "IG_LOGHI", None))
        didascalia = instagram.componi_didascalia(
            (cfg.IG_PREFISSO_PROVA if cfg.SOLO_INSTAGRAM else "")
            + cfg.IG_INTESTAZIONE.format(settimana=wl["settimana"], anno=wl["anno"]),
            [a.get("titolo_it") or a["titolo"] for a in articoli], corsi_ig,
            cfg.IG_CHIUSURA, cfg.IG_HASHTAG, data_leggibile=avvisi.data_leggibile)
        post = instagram.pubblica(voci, didascalia, cfg, dry_run=dry_run, parole=parole)
        pubblica_reel_podcast(wl, dry_run=dry_run)
        return post
    except Exception as e:
        log.error(f"Instagram non pubblicato: {e}")
        return None


def pubblica_reel_podcast(wl, dry_run=False):
    """Il Reel con l'estratto del podcast di questa corsa (se e' riuscito), come in EM. Mai
    bloccante. Id, 'dry-run' o None."""
    try:
        with open(cfg.PODCAST_ESITO, encoding="utf-8") as f:
            esito = json.load(f)
    except (OSError, ValueError):
        return None                      # nessun podcast in questa corsa (es. solo_instagram)
    mp4 = esito.get("mp4")
    if not esito.get("ok") or not mp4 or not os.path.exists(mp4):
        return None
    didascalia = instagram.componi_didascalia(
        cfg.IG_PODCAST_INTESTAZIONE.format(settimana=wl["settimana"], anno=wl["anno"]),
        [], None, cfg.IG_CHIUSURA, cfg.IG_HASHTAG)
    didascalia = instagram.con_credito_musica(didascalia, cfg, "PODCAST_MUSICA", "PODCAST_MUSICA_CREDITO")
    return instagram.pubblica_reel_podcast(mp4, esito.get("sezioni"), didascalia, cfg, dry_run=dry_run,
                                           saluti=esito.get("saluti"))


def build_html(articoli, stato, podcast_allegato=None):
    wl = numero_settimana()
    arts = ""
    for i, a in enumerate(articoli):
        colore = cfg.COLOR_EM if a.get("origine") == "em" else cfg.COLOR_ACCENT
        doi = (
            f' | <a href="https://doi.org/{esc(a["doi"])}" '
            f'style="font-family:monospace;font-size:11px;color:#0a4d68;text-decoration:none;">DOI</a>'
        ) if a.get("doi") else ""
        syn = ""
        if a.get("sintesi_it"):
            rel = (
                f'<br/><strong style="color:{colore};">{esc(a["rilevanza"])}</strong>'
                if a.get("rilevanza") else ""
            )
            syn = (
                f'<div style="background:#f4f8f4;border-left:3px solid {colore};'
                f'padding:12px 16px;font-family:Georgia,serif;font-size:14px;color:#2a2a2a;'
                f'line-height:1.6;margin-bottom:12px;">{esc(a["sintesi_it"])}{rel}</div>'
            )
        ab = ""
        if a.get("abstract"):
            ab = (
                '<details style="margin-bottom:10px;"><summary style="font-family:monospace;'
                'font-size:10px;color:#0a4d68;cursor:pointer;letter-spacing:1px;'
                'text-transform:uppercase;list-style:none;">Abstract (EN)</summary>'
                '<p style="font-family:Georgia,serif;font-size:12px;color:#666;line-height:1.65;'
                'margin-top:8px;padding:10px 12px;background:#fafafa;border:1px solid #eee;">'
                f'{esc(a["abstract"])}</p></details>'
            )
        arts += (
            '<tr><td style="padding:28px 32px 24px;border-bottom:1px solid #dde8dd;">'
            '<div style="margin-bottom:10px;">'
            f'<span style="font-family:monospace;font-size:12px;color:{colore};font-weight:700;">{str(i+1).zfill(2)}</span> '
            f'{_badge_html(a.get("origine"))}'
            f'<span style="font-family:monospace;font-size:11px;color:#aaa;">{esc(a["rivista"])} - {esc(a["data"])}</span>'
            f'{_badge_tipo_html(a.get("tipo"))}</div>'
            f'<a href="{esc(a["url"])}" style="font-family:Georgia,serif;font-size:19px;font-weight:700;'
            f'color:#1a1a1a;text-decoration:none;line-height:1.35;display:block;margin-bottom:6px;">{esc(a["titolo"])}</a>'
            f'<div style="font-family:monospace;font-size:12px;color:#999;font-style:italic;margin-bottom:14px;">{esc(a["autori"])}</div>'
            f'{syn}{_limite_html(a.get("limite"))}{ab}'
            f'<div><a href="{esc(a["url"])}" style="font-family:monospace;font-size:11px;color:#0a4d68;text-decoration:none;">PubMed {esc(a["pmid"])}</a>{doi}</div>'
            '</td></tr>'
        )
    _niv_nomi = [r["nlmta"] for r in cfg.RIVISTE_NIV]
    niv_str = " - ".join(_niv_nomi[:5])
    if len(_niv_nomi) > 5:
        niv_str += f" e altre {len(_niv_nomi) - 5}"
    nota = testo_nota(stato)
    disclaimer = (
        '<tr><td style="background:#fff8e1;padding:14px 32px;border-bottom:1px solid #f0e0a0;">'
        '<p style="font-family:Georgia,serif;font-size:13px;color:#8a6d00;margin:0;line-height:1.5;">'
        f'<strong>Nota:</strong> {esc(nota)}</p></td></tr>'
    ) if nota else ''
    loghi = [l for l in getattr(cfg, "LOGHI", []) if l.get("url")]
    h = getattr(cfg, "LOGO_ALTEZZA", 100)
    logo_html = (
        '<table cellpadding="0" cellspacing="0" border="0" style="margin-bottom:14px;"><tr>'
        '<td style="background:#ffffff;padding:6px 10px;border-radius:6px;">'
        + "".join(
            f'<img src="{esc(l["url"])}" alt="{esc(l.get("alt", ""))}" height="{h}" '
            f'style="display:inline-block;height:{h}px;width:auto;border:0;vertical-align:middle;'
            f'{"margin-left:16px;" if k else ""}" />'
            for k, l in enumerate(loghi))
        + '</td></tr></table>'
    ) if loghi else ""
    credito = getattr(cfg, "PODCAST_MUSICA_CREDITO", "") if podcast_allegato and os.path.exists(
        getattr(cfg, "PODCAST_MUSICA", "") or "") else ""
    riga_auguri = (
        f'<tr><td style="background:{cfg.AUGURI_COLORE};padding:16px 32px;text-align:center;'
        f'font-family:Georgia,serif;font-size:18px;font-weight:700;line-height:1.4;color:#ffffff;">'
        f'{esc(cfg.AUGURI)}</td></tr>'
    ) if cfg.AUGURI else ""
    if cfg.AUGURI_GIF:      # la GIF sta nel repository: non pesa sugli allegati
        riga_auguri = (
            f'<tr><td style="padding:0;line-height:0;"><img src="{esc(cfg.URL_RAW_REPO + cfg.AUGURI_GIF)}" '
            f'alt="{esc(cfg.AUGURI)}" width="640" style="display:block;width:100%;height:auto;border:0;" /></td></tr>'
        ) + riga_auguri
    riga_podcast = (
        f'      <tr><td style="background:#eef6ee;padding:14px 32px;border-bottom:1px solid #d5e5d5;">'
        f'<span style="font-family:monospace;font-size:10px;font-weight:700;letter-spacing:2px;'
        f'color:{cfg.COLOR_ACCENT};text-transform:uppercase;">Podcast</span>'
        f'<span style="font-family:Georgia,serif;font-size:15px;color:#2a2a2a;"> &nbsp;'
        f'{len(articoli)} articoli in due minuti: '
        f'{"il video è in allegato" if str(podcast_allegato).endswith(".mp4") else "lo trovi in allegato"}, '
        f'<em>{esc(os.path.basename(podcast_allegato))}</em>.</span>'
        + (f'<br/><span style="font-family:monospace;font-size:10px;color:#889;">{esc(credito)}</span>'
           if credito else "")
        + '</td></tr>'
    ) if podcast_allegato else ""
    return f'''<!DOCTYPE html>
<html lang="it">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>{esc(cfg.NOME_NEWSLETTER)}</title></head>
<body style="margin:0;padding:0;background:#eaf0ea;">
<table width="100%" cellpadding="0" cellspacing="0" bgcolor="#eaf0ea">
  <tr><td align="center" style="padding:32px 16px;">
    <table width="640" cellpadding="0" cellspacing="0" style="max-width:640px;width:100%;">
      {riga_auguri}
      <tr>
        <td style="background:{cfg.COLOR_DARK};padding:0;">
          <table width="100%" cellpadding="0" cellspacing="0">
            <tr><td style="background:{cfg.COLOR_ACCENT};height:4px;"></td></tr>
            <tr>
              <td style="padding:28px 32px 24px;">
                {logo_html}
                <div style="font-family:monospace;font-size:10px;color:#778;letter-spacing:3px;text-transform:uppercase;margin-bottom:8px;">
                  {esc(cfg.NOME_SERVIZIO)}
                </div>
                <h1 style="font-family:Georgia,serif;font-size:32px;color:#ffffff;margin:0 0 6px;font-weight:700;">
                  NIV Weekly<br/>
                  <em style="color:{cfg.COLOR_ACCENT};font-style:italic;">Digest a cura di Francesco Panero</em>
                </h1>
                <div style="font-family:monospace;font-size:11px;color:#667;">
                  Settimana {wl["settimana"]} - {wl["giorno"]} {wl["mese"]} {wl["anno"]} - {len(articoli)} articoli
                  ({stato["n_niv"]} NIV / {stato["n_em"]} med. urgenza)
                </div>
              </td>
              <td style="padding:28px 32px 24px;text-align:right;vertical-align:top;">
                <div style="font-family:monospace;font-size:52px;font-weight:700;color:#2a3a2e;letter-spacing:-3px;line-height:1;">
                  {str(wl["settimana"]).zfill(2)}
                </div>
                <div style="font-family:monospace;font-size:10px;color:#556;letter-spacing:3px;">WEEK</div>
              </td>
            </tr>
          </table>
        </td>
      </tr>
      <tr>
        <td style="background:#f0f5f0;padding:12px 32px;border-bottom:2px solid {cfg.COLOR_DARK};">
          <span style="font-family:monospace;font-size:10px;color:#889;letter-spacing:1px;">NIV: {niv_str} + generaliste</span>
        </td>
      </tr>
      {riga_podcast}
      {disclaimer}
      <tr><td style="background:#ffffff;"><table width="100%" cellpadding="0" cellspacing="0">{arts}</table></td></tr>
      <tr>
        <td style="background:{cfg.COLOR_DARK};padding:22px 32px;">
          <p style="font-family:monospace;font-size:10px;color:#556;margin:0;line-height:1.8;">
            Generato con {esc(cfg.ANTHROPIC_MODEL)} (Anthropic) a cura di Francesco Panero &middot; Fonte dati: PubMed RSS e ricerca tematica<br/>
            Le sintesi sono prodotte da AI e devono essere verificate prima dell'applicazione clinica.<br/>
            <a href="{cfg.NEWSLETTER_PAGE_URL}" style="color:{cfg.COLOR_ACCENT};">Condividi: invita un collega</a> · <a href="{cfg.NEWSLETTER_PAGE_URL}#unsub" style="color:#999;">Disiscriviti</a>
          </p>
        </td>
      </tr>
    </table>
  </td></tr>
</table></body></html>'''


def genera_podcast(articoli, wl, copione_file=None):
    """Il podcast della settimana, prima della mail: scrive articoli e schede in
    cfg.PODCAST_ARCHIVIO ed esegue 'podcast.py genera' in un processo separato, con un tempo massimo
    (cfg.PODCAST_TIMEOUT_MAIL). Con `copione_file` (array JSON) usa quel copione e salta Claude.
    Restituisce {"mp4": percorso, "mp3": percorso} (solo i file
    esistenti) o None. Mai eccezioni e mai bloccante: senza podcast la mail parte lo stesso."""
    try:
        if not getattr(cfg, "PODCAST_ABILITATO", False):
            return None
        if not cfg.PODCAST_DIPENDENZE_OK:
            log.warning("Podcast saltato: dipendenze non installate (vedi il passo del workflow)")
            return None
        if not cfg.GEMINI_API_KEY and cfg.PODCAST_MOTORE == "gemini":
            log.warning("Podcast non generato: manca il secret GEMINI_API_KEY")
            return None
        script = os.path.join(cfg.DIR_BASE, "podcast.py")
        if not os.path.exists(script):
            return None
        os.makedirs(cfg.PODCAST_DIR, exist_ok=True)
        schede, _ = instagram.genera_schede(articoli, wl, cfg, os.path.join(cfg.PODCAST_DIR, "schede"))
        if len(schede) != len(articoli):
            log.warning(f"Podcast: {len(schede)} schede per {len(articoli)} articoli, "
                        "nel video le mancanti sono sostituite dalla copertina")
            schede = []
        with open(cfg.PODCAST_ARCHIVIO, "w", encoding="utf-8") as f:
            json.dump({"settimana": wl["settimana"], "anno": wl["anno"], "pubblicati": articoli,
                       "immagini": [os.path.abspath(x) for x in schede]}, f, ensure_ascii=False,
                      default=str)
        try:
            os.remove(cfg.PODCAST_ESITO)          # mai leggere l'esito di una corsa precedente
        except OSError:
            pass
        log.info(f"Generazione del podcast (al massimo {cfg.PODCAST_TIMEOUT_MAIL // 60} minuti)...")
        inizio = time.time()
        try:
            subprocess.run([sys.executable, script, "genera", "--archivio", cfg.PODCAST_ARCHIVIO]
                           + (["--copione", copione_file] if copione_file else []),
                           cwd=cfg.DIR_BASE, timeout=cfg.PODCAST_TIMEOUT_MAIL, check=False)
        except subprocess.TimeoutExpired:
            log.warning(f"Podcast interrotto dopo {cfg.PODCAST_TIMEOUT_MAIL // 60} minuti: "
                        "la newsletter parte senza")
            return None
        try:
            with open(cfg.PODCAST_ESITO, encoding="utf-8") as f:
                esito = json.load(f)
        except Exception:
            esito = {}
        file = {k: esito[k] for k in ("mp4", "mp3") if esito.get(k) and os.path.exists(esito[k])}
        if esito.get("ok") and file:
            log.info(f"Podcast pronto in {(time.time() - inizio) / 60:.0f} minuti: "
                     + ", ".join(file.values()))
            return file
        log.warning(f"Podcast non generato ({esito.get('errore') or 'esito mancante'}): "
                    "la newsletter parte senza")
    except Exception as e:
        log.warning(f"Podcast non generato ({e}): la newsletter parte senza")
    return None


def allegato_podcast(podcast):
    """Il file del podcast da allegare alla mail: il primo di cfg.PODCAST_MAIL_ALLEGATI (prima il
    video, poi l'MP3) che sta entro cfg.MAIL_MAX_MB; None se non ce n'e'."""
    for tipo in cfg.PODCAST_MAIL_ALLEGATI if podcast else []:
        p = podcast.get(tipo)
        if not p:
            continue
        mb = os.path.getsize(p) / 1e6
        if mb <= cfg.MAIL_MAX_MB:
            return p
        log.warning(f"Podcast {tipo} non allegabile: {mb:.1f} MB, massimo {cfg.MAIL_MAX_MB}")
    return None


def _smtp_apri(tentativo):
    """Connessione a Gmail: porta 465 (SSL) al 1o e 3o tentativo, 587 (STARTTLS) al 2o, nel caso sia
    la 465 a essere bloccata. Restituisce il server (da usare con 'with')."""
    if tentativo % 2 == 1:
        s = smtplib.SMTP("smtp.gmail.com", 587, timeout=60)
        s.ehlo()
        s.starttls()
        s.ehlo()
        return s
    return smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60)


def invia_email(oggetto, html_body, destinatari, media=None):
    """Spedisce la newsletter (Bcc). `media`: il podcast da allegare (MP4 o MP3), facoltativo."""
    if not cfg.GMAIL_USER or not cfg.GMAIL_APP_PASSWORD:
        # Senza credenziali Gmail chiude la connessione al login ("Connection unexpectedly closed"):
        # meglio dire subito cosa manca che far sembrare un blocco di Google.
        mancanti = [n for n, v in (("GMAIL_USER", cfg.GMAIL_USER),
                                   ("GMAIL_APP_PASSWORD", cfg.GMAIL_APP_PASSWORD)) if not v]
        log.error(f"Invio impossibile: nell'ambiente del workflow manca {', '.join(mancanti)}")
        return False
    corpo = MIMEMultipart("alternative")
    corpo.attach(MIMEText(f"NIV Weekly Digest - {oggetto}", "plain", "utf-8"))
    corpo.attach(MIMEText(html_body, "html", "utf-8"))
    msg = corpo
    if media:
        try:
            with open(media, "rb") as f:
                dati = f.read()
            if media.endswith(".mp4"):
                parte = MIMEBase("video", "mp4")
                parte.set_payload(dati)
                encoders.encode_base64(parte)
            else:
                parte = MIMEAudio(dati, _subtype="mpeg")
            parte.add_header("Content-Disposition", "attachment", filename=os.path.basename(media))
            msg = MIMEMultipart("mixed")
            msg.attach(corpo)
            msg.attach(parte)
        except Exception as e:
            log.warning(f"Podcast non allegato ({media}): {e}")
            msg, media = corpo, None
    msg["Subject"] = oggetto
    msg["From"]    = f"NIV Weekly Digest <{cfg.GMAIL_USER}>"
    msg["To"]      = cfg.GMAIL_USER
    msg["Bcc"]     = ", ".join(destinatari)
    pause = list(getattr(cfg, "SMTP_PAUSE_S", ()))
    for tentativo in range(len(pause) + 1):
        porta = "587/STARTTLS" if tentativo % 2 else "465/SSL"
        fase = "connessione"
        try:
            with _smtp_apri(tentativo) as smtp:
                fase = "accesso"
                smtp.login(cfg.GMAIL_USER, cfg.GMAIL_APP_PASSWORD)
                fase = "invio"
                smtp.send_message(msg)
            log.info(f"Email inviata a {len(destinatari)} destinatari (Bcc)"
                     + (f", podcast {os.path.basename(media)} allegato" if media else "")
                     + (f" (al tentativo {tentativo + 1})" if tentativo else ""))
            return True
        except (smtplib.SMTPServerDisconnected, ConnectionError, TimeoutError) as e:
            # Gmail ha chiuso la connessione (limite, controllo di sicurezza): si riprova dopo una pausa
            if tentativo >= len(pause):
                log.error(f"Invio fallito ({porta}, fase: {fase}): {e}")
                return False
            log.warning(f"Invio SMTP ({porta}, fase: {fase}): {e} - riprovo tra {pause[tentativo]} s")
            time.sleep(pause[tentativo])
        except Exception as e:
            log.error(f"Invio fallito ({porta}, fase: {fase}): {e}")
            return False
    return False


def rinvia_email(articoli, wl):
    """Rimanda SOLO la mail di una corsa gia' fatta (ripubblica.py, voce 'email'), con gli articoli e
    il podcast di quella corsa (se c'era): niente Claude o Gemini, niente Telegram o social. Va usata
    solo se la mail e' fallita: ai destinatari arriva di nuovo. Con DRY_RUN prepara l'anteprima senza
    spedire. True se la mail e' partita."""
    try:
        with open(cfg.PODCAST_ESITO, encoding="utf-8") as f:
            esito = json.load(f)
    except Exception:
        esito = {}
    podcast = {k: esito[k] for k in ("mp4", "mp3") if esito.get(k) and os.path.exists(esito[k])} \
        if esito.get("ok") else None
    media = allegato_podcast(podcast)
    n_niv = sum(a.get("origine") == "niv" for a in articoli)
    stato = {"n_niv": n_niv, "n_em": len(articoli) - n_niv, "filtro_ko": False}
    html_body = build_html(articoli, stato, podcast_allegato=media)
    oggetto = f"NIV Weekly Digest - Settimana {wl['settimana']}/{wl['anno']}"
    if cfg.DRY_RUN:
        with open(cfg.DRY_RUN_FILE, "w", encoding="utf-8") as f:
            f.write(html_body)
        log.info(f"Email (prova a vuoto): anteprima in {cfg.DRY_RUN_FILE}, podcast "
                 f"{os.path.basename(media) if media else 'nessuno'}")
        return True
    destinatari = carica_destinatari()
    log.info(f"Email: rimando la newsletter della settimana {wl['settimana']}/{wl['anno']} a "
             f"{len(destinatari)} destinatari")
    ok = invia_email(oggetto, html_body, destinatari, media=media)
    if not ok and media:
        log.warning("Invio con il podcast fallito: riprovo senza allegato")
        ok = invia_email(oggetto, build_html(articoli, stato), destinatari)
    log.info("=== Email: OK ===" if ok else "=== Email: FALLITO ===")
    return ok


# ─── Telegram ────────────────────────────────────────────────

def telegram_send_message(bot_token, chat_id, text):
    payload = json.dumps({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            resp = json.loads(r.read().decode("utf-8"))
        if not resp.get("ok"):
            log.error(f"Telegram API errore: {resp}")
            return False
        return True
    except Exception as e:
        log.error(f"Telegram invio fallito: {e}")
        return False


def build_tg_header(articoli, stato):
    wl = numero_settimana()
    auguri = f"{cfg.AUGURI_EMOJI} <b>{esc(cfg.AUGURI)}</b>\n\n" if cfg.AUGURI else ""
    testo = (
        f"{auguri}"
        f"🫁 <b>NIV Weekly Digest</b>\n"
        f"Settimana {wl['settimana']} · {wl['giorno']} {wl['mese']} {wl['anno']}\n"
        f"<i>{esc(cfg.NOME_SERVIZIO)}</i>\n\n"
        f"📚 {len(articoli)} articoli: {stato['n_niv']} sul supporto ventilatorio, "
        f"{stato['n_em']} di medicina d'urgenza\n"
    )
    nota = testo_nota(stato)
    if nota:
        testo += f"\n⚠️ <i>{esc(nota)}</i>\n"
    return testo + ("━" * 25)


def build_tg_articolo(i, a):
    """NB: parse_mode=HTML richiede l'escape di <, > e & nei testi dinamici,
    altrimenti l'API rifiuta il messaggio."""
    tag = "🚑 MED. URGENZA" if a.get("origine") == "em" else "🫁 NIV"
    meta = cfg.TIPI_ARTICOLO.get(a.get("tipo") or "")
    tipo_tag = f" · {meta['label'].upper()}" if meta else ""
    parti = [
        f"<b>{i}. {esc(a['titolo'])}</b>",
        f"<code>{tag}</code> · <i>{esc(a['rivista'])} · {esc(a['data'])}{esc(tipo_tag)}</i>",
    ]
    if a.get("autori"):
        parti.append(f"👤 {esc(a['autori'])}")
    parti.append("")
    if a.get("sintesi_it"):
        parti.append(esc(a["sintesi_it"]))
    if a.get("rilevanza"):
        parti.append(f"\n🎯 <b>Rilevanza:</b> {esc(a['rilevanza'])}")
    limite = (a.get("limite") or "").strip()
    if limite and limite != cfg.LIMITE_NON_DESUMIBILE:
        parti.append(f"⚠️ <b>Limite:</b> {esc(limite)}")
    parti.append("")
    link = f'🔗 <a href="{esc(a["url"])}">PubMed {esc(a["pmid"])}</a>'
    if a.get("doi"):
        link += f' · <a href="https://doi.org/{esc(a["doi"])}">DOI</a>'
    parti.append(link)
    return "\n".join(parti)


def build_tg_footer():
    return (
        f"{'━' * 25}\n"
        f"📬 <a href=\"{cfg.NEWSLETTER_PAGE_URL}\">Iscriviti alla newsletter via email</a>\n"
        f"🤖 Sintesi generate con Claude (Anthropic) · Fonte: PubMed\n"
        f"⚠️ Le sintesi AI vanno verificate sulle fonti primarie."
    )


def invia_podcast_telegram(podcast, wl, n_articoli):
    """Il podcast anche sul canale Telegram, dopo i messaggi della newsletter (telegram_podcast.py).
    Mai bloccante. message_id o None."""
    try:
        if not podcast or not getattr(cfg, "TELEGRAM_PODCAST", True):
            return None
        articoli = "Un articolo" if n_articoli == 1 else f"{n_articoli} articoli"
        testo = cfg.TELEGRAM_PODCAST_TESTO.format(settimana=wl["settimana"], anno=wl["anno"], articoli=articoli)
        credito = getattr(cfg, "PODCAST_MUSICA_CREDITO", "")
        if credito and os.path.exists(getattr(cfg, "PODCAST_MUSICA", "") or ""):
            testo += f"\n<i>{esc(credito)}</i>"
        return telegram_podcast.invia_podcast(podcast, testo,
                                              titolo=f"{cfg.PODCAST_TITOLO} {wl['settimana']}/{wl['anno']}")
    except Exception as e:
        log.error(f"Telegram: podcast non inviato ({e})")
        return None


def invia_telegram(articoli, stato, corsi=None):
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not bot_token or not chat_id:
        log.warning("TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID mancanti - salto Telegram")
        return False
    successi = 0
    auguri_gif.invia_telegram(bot_token, chat_id, cfg)      # solo nel periodo degli auguri
    if telegram_send_message(bot_token, chat_id, build_tg_header(articoli, stato)):
        successi += 1
    time.sleep(1)
    # Avviso corsi (se ce ne sono, con locandina), subito dopo l'intestazione
    n_corsi = len(corsi or [])
    if n_corsi:
        ok_corsi, _ = avvisi.invia_telegram(
            bot_token, chat_id, corsi,
            lambda testo: telegram_send_message(bot_token, chat_id, testo))
        successi += ok_corsi
    for i, a in enumerate(articoli, 1):
        msg = build_tg_articolo(i, a)
        if len(msg) > 4096:
            msg = msg[:4090] + "\n…"
        if telegram_send_message(bot_token, chat_id, msg):
            successi += 1
        time.sleep(1)
    if telegram_send_message(bot_token, chat_id, build_tg_footer()):
        successi += 1
    totale = len(articoli) + 2 + n_corsi
    log.info(f"Telegram: inviati {successi}/{totale} messaggi al canale")
    return successi == totale


def _main():
    cfg.valida_config()
    wl = numero_settimana()
    log.info(f"=== NIV Weekly Digest - settimana {wl['settimana']}/{wl['anno']} ===")

    if cfg.DRY_RUN:
        log.warning("=== MODALITA' DRY RUN ATTIVA: nessun invio ===")
        destinatari = []
    elif cfg.SOLO_PODCAST:
        destinatari = [cfg.SOLO_PODCAST_A or cfg.GMAIL_USER]
        log.warning("=== MODALITA' SOLO PODCAST: la mail col podcast va solo a "
                    f"{'AVVISI_EMAIL' if cfg.SOLO_PODCAST_A else 'GMAIL_USER'}, niente iscritti, Telegram o social ===")
    else:
        destinatari = carica_destinatari()

    candidati = raccogli_candidati(cfg.GIORNI_RICERCA)
    if len(candidati) < cfg.ARTICOLI_FINALI + 3:
        log.warning(f"Solo {len(candidati)} a {cfg.GIORNI_RICERCA}g - estendo a {cfg.GIORNI_RICERCA_ESTESO}g")
        candidati = raccogli_candidati(cfg.GIORNI_RICERCA_ESTESO)
    if not candidati:
        log.error("Nessun articolo trovato")
        return False

    selezionati, stato = componi_selezione(candidati)
    log.info(f"Selezione finale: {len(selezionati)} articoli "
             f"({stato['n_niv']} NIV + {stato['n_em']} EM)")
    if not selezionati:
        log.error("Selezione vuota")
        return False

    selezionati = sintetizza_articoli(selezionati)
    n_selezionati = len(selezionati)
    approvati = verifica_sintesi(selezionati)

    # Posti lasciati liberi dagli esclusi: si riempiono con la riserva di medicina d'urgenza del
    # filtro, con sintesi e controllo come gli altri. Se anche quelli non passano, si prova il
    # successivo; finita la riserva la newsletter esce corta.
    riserva = list(stato.get("riserva") or [])
    while len(approvati) < cfg.ARTICOLI_FINALI and riserva:
        k = cfg.ARTICOLI_FINALI - len(approvati)
        lotto, riserva = riserva[:k], riserva[k:]
        log.warning(f"Ripescaggio: {len(lotto)} articoli di medicina d'urgenza dalla riserva "
                    f"al posto degli esclusi ({', '.join(a['pmid'] for a in lotto)})")
        lotto = sintetizza_articoli(lotto)
        n_selezionati += len(lotto)
        approvati += verifica_sintesi(lotto)
    selezionati = approvati

    # Una newsletter senza sintesi in italiano non va spedita: e' il sintomo di
    # chiamate API fallite, e un digest svuotato erode la fiducia dei lettori
    # piu' di un invio mancato, che invece si nota e si indaga.
    con_sintesi = [a for a in selezionati if a.get("sintesi_it")]
    if len(con_sintesi) < cfg.MINIMO_ARTICOLI:
        log.error(
            f"Solo {len(con_sintesi)}/{n_selezionati} articoli hanno una sintesi verificata "
            f"(minimo {cfg.MINIMO_ARTICOLI}): INVIO ANNULLATO. "
            "Controllare il report di qualità e gli errori API."
        )
        return False
    selezionati = con_sintesi
    salva_archivio(wl, selezionati)
    stato['n_niv'] = sum(a.get('origine') == 'niv' for a in selezionati)
    stato['n_em'] = len(selezionati) - stato['n_niv']

    corsi = avvisi.carica_corsi("niv", base_url=cfg.URL_RAW_REPO)
    if corsi:
        log.info("Avvisi corsi: " + "; ".join(
            f"{c['titolo'][:50]} ({avvisi.data_leggibile(c)})" for c in corsi))
    # Gli avvisi dei corsi (con locandina) vanno solo su Telegram, non nella mail.
    # Il podcast si genera prima della mail e parte allegato; nella prova solo-Instagram non serve.
    podcast = None if cfg.SOLO_INSTAGRAM else genera_podcast(selezionati, wl)
    media = allegato_podcast(podcast)
    html_body = build_html(selezionati, stato, podcast_allegato=media)

    if cfg.DRY_RUN:
        with open(cfg.DRY_RUN_FILE, "w", encoding="utf-8") as f:
            f.write(html_body)
        log.info("=== DRY RUN: nessun invio, né email né Telegram ===")
        log.info(f"Anteprima HTML scritta in {cfg.DRY_RUN_FILE}")
        log.info("--- SELEZIONE FINALE ---")
        for k, a in enumerate(selezionati, 1):
            tipi = ", ".join(a.get("pubtypes") or []) or "tipo n/d"
            # La categoria esiste solo per gli articoli del filtro NIV: sui
            # sostitutivi di medicina d'urgenza non ha significato.
            cat = f"/{a['categoria']}" if a.get("origine") == "niv" and a.get("categoria") else ""
            log.info(f"  {k:02d}. [{a['pmid']}] {a['rivista']} "
                     f"({a.get('origine', '?')}{cat}) - {tipi}")
            log.info(f"      {a['titolo'][:120]}")
            log.info(f"      badge: {a.get('tipo') or 'nessuno'}")
            log.info(f"      rilevanza: {(a.get('rilevanza') or '')[:160]}")
            log.info(f"      limite: {(a.get('limite') or '')[:160]}")
        pubblica_instagram(selezionati, wl, dry_run=True)
        log.info("Podcast da allegare: " + (media or "nessuno (la mail partirebbe senza)"))
        log.info("=== OK (dry run) ===")
        return True

    if cfg.SOLO_PODCAST:
        if not media:
            log.error("Solo podcast: podcast non generato (vedi le righe 'Podcast' e 'Gemini')")
            return False
        ok = invia_email(f"[Prova podcast] NIV Weekly Digest - Settimana {wl['settimana']}/{wl['anno']}",
                         html_body, destinatari, media=media)
        log.info("=== Solo podcast: mail di prova inviata ===" if ok else
                 "=== Solo podcast: mail di prova NON inviata ===")
        return ok

    if cfg.SOLO_INSTAGRAM:
        log.warning("=== MODALITA' SOLO INSTAGRAM (prova): nessuna email o Telegram ===")
        post = pubblica_instagram(selezionati, wl)
        log.info("=== Instagram: carosello OK ===" if post else
                 "=== Instagram: carosello NON pubblicato (vedi le righe 'Instagram:') ===")
        return bool(post)

    oggetto = f"NIV Weekly Digest - Settimana {wl['settimana']}/{wl['anno']}"
    ok_email = invia_email(oggetto, html_body, destinatari, media=media)
    if not ok_email and media:
        # Meglio la newsletter senza podcast che nessuna newsletter (allegato troppo pesante, ecc.).
        log.warning("Invio con il podcast fallito: riprovo senza allegato")
        ok_email = invia_email(oggetto, build_html(selezionati, stato), destinatari)
    ok_telegram = invia_telegram(selezionati, stato, corsi)
    invia_podcast_telegram(podcast, wl, len(selezionati))
    pubblica_instagram(selezionati, wl)

    log.info("=== Email: OK ===" if ok_email else "=== Email: FALLITO ===")
    log.info("=== Telegram: OK ===" if ok_telegram else "=== Telegram: FALLITO o non configurato ===")
    return ok_email


def verifica_sintesi(articoli):
    """Controllo di qualita' delle sintesi (quality.py), con un tentativo di correzione per
    articolo. Restituisce gli articoli approvati; gli altri finiscono nel log come esclusi."""
    approvati = []
    for art in articoli:
        verifica = controlla_sintesi(art, chiama_claude)
        if (not verifica['approvato'] and art.get('bibliografia_verificata') and
                art.get('sintesi_it') and verifica['verifica_ai'] in ('pass', 'fail')):
            precedente = verifica
            log.warning('PMID %s: un tentativo di correzione della sintesi', art['pmid'])
            sintetizza(art, correzioni={'errori': precedente['errori'],
                                      'sintesi_precedente': art['sintesi_it']})
            verifica = controlla_sintesi(art, chiama_claude)
            verifica['tentativo_precedente'] = precedente
        verifica['fonti'] = art.get('fonti', [])
        verifica['rivista'] = art.get('nlmta', '')
        verifica['bibliografia_differenze_corrette'] = art.get('bibliografia_differenze_corrette', [])
        QUALITA['sintesi'].append(verifica)
        if verifica['approvato']:
            approvati.append(art)
        else:
            log.error('PMID %s escluso dai controlli: %s', art['pmid'], verifica['errori'])
    return approvati


def main():
    QUALITA.clear()
    QUALITA.update(raccolte=[], sintesi=[], esito='in_corso',
                   data=datetime.now(timezone.utc).isoformat(), fase_riviste=cfg.FASE_RIVISTE)
    try:
        ok = _main()
        QUALITA['esito'] = 'ok' if ok else 'fallito_o_bloccato'
        return ok
    except Exception as exc:
        QUALITA.update(esito='errore', errore=str(exc))
        raise
    finally:
        salva_report(QUALITA, cfg.QUALITY_REPORT_FILE, cfg.QUALITY_REPORT_MD)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
