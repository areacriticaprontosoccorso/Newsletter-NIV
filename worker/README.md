# Iscritti di NIV nel KV privato di Cloudflare — guida passo passo

Oggi la pagina di iscrizione chiama il Worker `newsletter-niv` e l'elenco è `subscribers.json`, **un file pubblico del
repo**. Questa modifica sposta l'elenco nel KV di Cloudflare, visibile solo a chi accede al tuo account:

```
pagina (GitHub Pages) ──POST /subscribe, /unsubscribe──▶ Worker ──▶ KV (privato, Cloudflare)
workflow dell'invio  ──GET /export + token─────────────▶ Worker ──▶ elenco → destinatari della mail
```

**Finché non si fanno i passi 1-5 non cambia nulla**: il codice dell'invio usa ancora `subscribers.json`.
Si passa al KV quando in GitHub esistono la variabile `ISCRITTI_URL` e il secret `ISCRITTI_TOKEN` (passo 5).
L'indirizzo del Worker e la pagina restano gli stessi.

Il codice del Worker è lo stesso per EM, POCUS e NIV (`worker/worker.js`); cambia solo il nome in `wrangler.toml`.

## 1. Il KV
Cloudflare → *Workers & Pages* → *KV* → *Create a namespace* → nome `newsletter-niv-iscritti`.
Copia l'**ID** e scrivilo in `worker/wrangler.toml` (riga `id = ...`) se userai Wrangler.

## 2. Il token dell'elenco
Una parola d'ordine lunga, che conoscono solo il Worker e il workflow. Generala **sul tuo computer**:

```
python -c "import secrets; print(secrets.token_hex(32))"
```

Non incollarla in chat, in un file del repo o nel log. Si usa due volte, identica: nel Worker come secret
`EXPORT_TOKEN` (passo 3) e su GitHub come secret `ISCRITTI_TOKEN` (passo 5).

## 3. Sostituire il codice del Worker `newsletter-niv`
**Dal sito di Cloudflare**
1. *Workers & Pages* → `newsletter-niv` → *Edit code*. Copia il codice attuale in un file tuo (per tornare indietro),
   poi cancella e incolla tutto `worker/worker.js` → *Deploy*.
2. *Settings* → *Bindings* → *Add* → *KV namespace*: variabile **`SUBSCRIBERS`**, namespace `newsletter-niv-iscritti`.
3. *Settings* → *Variables and Secrets*: `ALLOWED_ORIGIN` (testo) = `https://areacriticaprontosoccorso.github.io`
   (senza barra finale, deve essere identico al valore già presente); aggiungi il secret **`EXPORT_TOKEN`** (passo 2).
4. Se il Worker attuale usa un token di GitHub per scrivere `subscribers.json`, **cancellalo** da *Variables and Secrets*
   e revocalo su GitHub (*Settings → Developer settings → Personal access tokens*): non serve più.

Da questo momento le nuove iscrizioni e disiscrizioni vanno nel KV. **Fai subito il passo 4**: finché non
importi l'elenco, chi si disiscrive non è ancora nel KV e verrebbe reimportato.
Oppure da terminale: `cd worker && npx wrangler deploy`, poi `npx wrangler secret put EXPORT_TOKEN`.

## 4. Portare gli iscritti di oggi nel KV
1. `git pull` (l'elenco deve essere quello di adesso).
2. `python worker/prepara_import.py subscribers.json` → crea `kv-bulk.json` conservando le date di iscrizione
   (stampa solo i conteggi).
3. `cd worker && npx wrangler kv bulk put ../kv-bulk.json --binding SUBSCRIBERS --remote`
4. Cancella `kv-bulk.json` (è anche nel `.gitignore`).

## 5. Prova e collegamento
1. Con il token: `curl -H "Authorization: Bearer $TOKEN" https://newsletter-niv.areacriticaprontosoccorso.workers.dev/stat`
   → `totale` deve coincidere con il numero di iscritti di `subscribers.json`. Senza token, `/export` risponde 401.
2. Dalla pagina iscrivi un tuo indirizzo di prova e controlla che compaia in `/export`; poi disiscrivilo.
3. GitHub → *Settings* → *Secrets and variables* → *Actions*: secret **`ISCRITTI_TOKEN`** (il token del passo 2) e
   *variable* **`ISCRITTI_URL`** = `https://newsletter-niv.areacriticaprontosoccorso.workers.dev`.
   Il workflow li passa già al codice. Dal prossimo invio i destinatari arrivano dal KV.
4. Prova a vuoto: *Run workflow* con `dry_run` e controlla nel log «Destinatari: N (… fissi + … iscritti)».

Se lo scarico fallisce (rete, token sbagliato) la newsletter parte lo stesso verso i soli destinatari fissi,
**mai** con il vecchio file, e nel log c'è un `ERROR` («Iscritti non scaricati»): `avviso.py` ti scrive.

## 6. Togliere l'elenco da GitHub
Solo dopo almeno un invio riuscito dal KV: elimina `subscribers.json` dal repo (`git rm subscribers.json`, PR, merge).
**Attenzione: la cronologia di Git conserva il file.** Chi guarda i commit vecchi vede ancora gli indirizzi.
Cancellarli del tutto richiede di riscrivere la cronologia (`git filter-repo` + force push, e chiedere a GitHub di
ripulire le copie in cache e i fork): è una scelta distruttiva da fare con calma, non è inclusa qui.

## Protezione dagli abusi
Nel Worker: solo la pagina ufficiale può iscrivere (controllo dell'origine e CORS), campo-trappola per i bot,
validazione dell'indirizzo, risposta identica se l'indirizzo c'era già. In più, consigliato su Cloudflare:
*Security* → *WAF* → *Rate limiting rules*, per esempio 10 richieste ogni 10 secondi per IP, azione *Block*.

## Limiti da conoscere
- **Nessuna conferma per email** (come prima): chiunque può iscrivere un indirizzo altrui.
- **La disiscrizione è per indirizzo**: la mail parte in Bcc a tutti, quindi non ha un link personale firmato.
  I destinatari fissi (nello script) non si disiscrivono dalla pagina: si tolgono dal codice.
- KV, piano gratuito: 1.000 scritture e 100.000 letture al giorno. Bastano di molto.
- Gli indirizzi non sono cifrati nel KV, ma li vede solo chi accede al tuo account Cloudflare.
- Prove senza rete: `node --test worker/worker.test.mjs` e `python -m unittest tests.test_iscritti`.
