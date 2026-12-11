# Newsletter-NIV


## Selezione: solo articoli validati

Il digest pubblica soltanto gli articoli confermati dai filtri AI (NIV e, per le
posizioni libere, medicina d'urgenza). Nessun articolo viene aggiunto per
raggiungere un numero: anche uno solo puo' essere pubblicato. Se il filtro NIV non
risponde, o se nessun articolo supera i controlli, la newsletter non viene inviata
e GitHub Actions segnala l'errore.

**Riserva di medicina d'urgenza.** Il filtro restituisce sempre, oltre agli articoli NIV, fino a
`RISERVA_EM` (3) articoli di medicina d'urgenza di riserva, anche quando i NIV sono 5. Se il controllo
di qualità delle sintesi esclude qualche articolo, i posti si riempiono dalla riserva, nell'ordine:
sintesi con il prompt della medicina d'urgenza e stesso controllo (con un tentativo di correzione).
Se anche un ripescato non passa si prova il successivo; finita la riserva la newsletter esce corta.
Nel log: «Ripescaggio: N articoli di medicina d'urgenza dalla riserva». `RISERVA_EM = 0` la spegne.

Test offline: `python -m unittest discover -s tests -v` (eseguiti sulle PR e prima di ogni invio).

### Chiamate API per run

Filtro NIV+EM in una sola chiamata (due stadi nello stesso prompt), sintesi di tutti
gli articoli in una sola chiamata, poi un controllo per articolo: 7 chiamate con 5
articoli. Con `INTEGRA_CON_EM = False` il filtro e' solo NIV. Solo nelle settimane con articoli
esclusi dal controllo: una sintesi e un controllo in più per i ripescati dalla riserva.

## Avvisi dei corsi

I corsi organizzati da Francesco Panero compaiono ogni settimana, finche' non sono passati:
solo in un messaggio Telegram, subito dopo l'intestazione (non nella mail).
Si gestiscono dal file **`corsi.json`** (da GitHub: apri il file, matita, modifica,
*Commit changes*). Nessuna modifica al codice.

```json
{
  "corsi": [
    {
      "titolo": "Corso base di ecografia in emergenza-urgenza",
      "data_inizio": "2026-11-14",
      "data_fine": "2026-11-15",
      "ora": "9:00–17:00",
      "luogo": "Torino, Ospedale San Giovanni Bosco",
      "descrizione": "Due giornate con parte pratica su simulatori e modelli vivi.",
      "posti": "Massimo 20 partecipanti",
      "iscrizioni_fino": "2026-11-07",
      "link": "https://...",
      "newsletter": ["pocus", "niv"],
      "mostra_dal": "2026-10-01",
      "attivo": true
    }
  ]
}
```

- Obbligatori: `titolo` e `data_inizio` (formato `AAAA-MM-GG`). Tutto il resto e' facoltativo.
- `data_fine`: per i corsi di piu' giorni. L'avviso resta fino all'ultimo giorno incluso, poi sparisce da solo.
- `newsletter`: dove mostrarlo (`pocus`, `niv`); se manca, compare in entrambe.
- `ogni_settimane`: frequenza dell'avviso (es. `2` = a settimane alterne; se manca, ogni settimana). L'ultima uscita prima del corso lo annuncia sempre; con `mostra_dal` le settimane si contano da quella data.
- `mostra_dal`: non mostrarlo prima di quella data. `attivo: false`: sospende l'avviso senza cancellarlo.
- Al massimo **2 corsi** per uscita, i piu' vicini nel tempo.
- `immagine`: locandina del corso. Carica il file nella cartella `locandine/` (GitHub: *Add file > Upload files*) e scrivi `"immagine": "locandine/nome-file.jpg"`; in alternativa un URL `https://...`. Formati jpg, png, gif, massimo 5 MB (meglio sotto 1 MB). Compare in cima all'avviso nella mail (cliccabile se c'e' il `link`), come foto su Telegram. Se il file manca o e' troppo grande l'avviso esce senza locandina.
- Un esempio completo e' in `corsi.esempio.json`.
- Se il file ha un errore, la newsletter parte lo stesso senza avvisi e il run di GitHub Actions mostra un avviso giallo ("Controlla corsi.json"). `python corsi.py` lo controlla in locale.

## Avvisi per email (errori e invii incompleti)

Alla fine di ogni run (`avviso.py`, ultimo passo del workflow) il log del run viene letto e, **solo se qualcosa è andato storto**, parte un'email a `AVVISI_EMAIL`. Se va tutto bene non arriva nulla. Conta come problema: il job fallito, le righe `ERROR` del log, e le righe `WARNING` che dicono che qualcosa non è uscito («non pubblicato», «fallito», «non programmato»...). I tentativi ripetuti («tentativo 1/3») non contano. Nell'email: le righe da guardare (senza token né indirizzi) e il link al run.

Serve il secret `AVVISI_EMAIL` (l'indirizzo che riceve gli avvisi; senza, l'avviso va all'indirizzo mittente della newsletter). Non partono nelle prove (`dry_run`, `solo_*`). Un avviso che non riesce a partire non fa mai fallire il run. `avviso.py` è una copia identica nei tre repo (EM, POCUS, NIV): se lo modifichi, modificalo in tutti e tre.

## Instagram

Il venerdì, dopo la mail, esce su Instagram **un carosello** con le schede degli articoli e la locandina del corso NIV. Le diapositive sono
JPEG 4:5 (1080x1350): le schede e le locandine stanno intere, con bande bianche ai lati. Nel testo
ci sono l'elenco degli articoli, i corsi in programma e `www.ecm.unito.it`; la didascalia rispetta i
limiti di Instagram (2200 caratteri, 30 hashtag). La locandina esce ogni settimana, a prescindere
dalla frequenza dell'avviso su Telegram e in mail.

**Schede essenziali.** Le schede di Instagram sono diverse da quelle della mail e di Facebook: solo
numero, tipo di studio, rivista e data, titolo (in italiano) e il riquadro «Perché conta» (la rilevanza;
in mancanza, la prima frase della sintesi), con il PubMed ID. I caratteri si adattano da soli alla
lunghezza del titolo. Il codice è `instagram.py` (`dati_scheda`, `html_scheda`, `genera_schede`).

**Prima diapositiva: la pagina di iscrizione.** Il carosello e il Reel aprono con una diapositiva fatta di titolo di presentazione, schermata di `index.html` (la pagina di iscrizione, ripresa dal repo: è la stessa che pubblica GitHub Pages) in una finestra di browser con l'indirizzo vero, e l'invito «Iscriviti alla newsletter · link in bio». Nel Reel dura 4 s. Titolo, sottotitolo e invito si cambiano in `config.py` (`IG_COPERTINA_TITOLO`, `IG_COPERTINA_SOTTOTITOLO`, `IG_COPERTINA_INVITO`); `IG_COPERTINA_ISCRIZIONE = False` la toglie. Se la schermata non si genera, il carosello esce senza (nel log: «prima immagine non generata»). Il codice è `genera_copertina_iscrizione` in `instagram.py`.

**Loghi in chiusura.** L'ultima diapositiva del carosello e l'ultima dei Reel (3 s; anche in coda all'estratto del podcast, in EM) è sempre `loghi/chiusura.png`, con i tre loghi (Medicina d'Emergenza-Urgenza, Pronto Soccorso Area Critica, Emergency Ultrasound School Turin). Per cambiarla basta sostituire il file (1080x1350); `IG_LOGHI` in `config.py` ne indica il percorso.

**Invito sulle locandine dei Reel.** `REEL_INVITO_LOCANDINA` e `REEL_INVITO_SOTTO` in `config.py`; vuoto = nessuna scritta. Acceso: nei Reel (e quindi anche su Facebook e X) la locandina ha in testa «Sei un medico d'emergenza-urgenza? Partecipa ai nostri corsi!» con sotto «Date, sede e iscrizioni nella newsletter»; la locandina sta intera sotto, su fondo scuro. Il carosello non cambia. Il codice è `diapositive_reel` in `instagram.py`.

**Musica.** Il Reel delle schede ha la musica se nel repo c'è `musica/sottofondo.mp3` (`IG_MUSICA`); allora in fondo alla didascalia del Reel va il credito `IG_MUSICA_CREDITO` (licenza CC BY: l'autore va citato). Senza il file il Reel resta muto e senza credito.

**Rimandare la sola mail, se è fallita.** Se nel log compare `=== Email: FALLITO ===` (per esempio `Connection unexpectedly closed` da Gmail) e le altre uscite sono andate bene, **non rilanciare tutto**: duplicheresti Telegram e Reel. Actions → NIV Weekly Digest → *Run workflow* → spunta **rimanda_email**. Il workflow cerca la corsa di questa settimana (anche rossa) in cui la mail risulta fallita e la rimanda a tutti i destinatari con articoli e podcast di quella corsa (se c'era), senza chiamare Claude o Gemini e senza toccare Telegram o social. Se in quella corsa la mail è partita, **non** la rimanda, così non si duplica. Con **run_id** si sceglie una corsa precisa e allora la mail parte comunque (con un avviso se il log la dava per spedita). Prima, se l'errore è di accesso, aggiorna il secret `GMAIL_APP_PASSWORD` (le password per app si revocano cambiando la password dell'account). L'invio SMTP riprova da solo dopo 30 s e 2 min se Gmail chiude la connessione (`SMTP_PAUSE_S` in `config.py`). Equivale a *ripubblica_reel* con `ripubblica_cosa` = `email`.

**Rifare il podcast e rimandare la mail con il podcast.** Se il podcast è stato scartato (la mail è uscita senza) e lo vuoi mandare comunque: Actions → NIV Weekly Digest → *Run workflow* → spunta **rigenera_podcast**. Il workflow cerca la corsa di questa settimana (anche rossa) con il copione salvato in `podcast/esito.json` e il podcast non riuscito (o usa **run_id**), rifà **solo la voce** con lo stesso copione (`podcast.py genera --copione`: nessuna chiamata a Claude; restano le chiamate di sintesi a Gemini e la verifica Whisper, circa 5-8 minuti) e, **solo se la voce passa i controlli**, rimanda la mail con il podcast a tutti i destinatari come **seconda mail** (stesso oggetto: chi l'ha già ricevuta la riceve di nuovo). Se la voce viene scartata di nuovo non parte nessuna mail e il log lo dice. Con **dry_run** prepara voce e anteprima senza spedire (dry_run vale ora anche per *rimanda_email* e *ripubblica_reel*). Voce `podcast_email` di `ripubblica.py`.

**Ripubblicare solo i Reel falliti.** Actions → NIV Weekly Digest → *Run workflow* → spunta **ripubblica_reel**. Scarica l'artifact dell'ultima corsa vera di questa settimana (o della corsa `run_id`), rimette archivio, schede e podcast di quella corsa, rifà i Reel con il codice attuale e pubblica solo le voci di **ripubblica_cosa** (predefinite: `ig_schede,ig_podcast`; ammesse: `ig_schede`, `ig_podcast`, `x`, `carosello`). Niente mail, Telegram o post di Facebook; nessuna chiamata a Claude. Con **dry_run** prepara i file senza pubblicare. Serve che la corsa originale abbia salvato `archivio/` nell'artifact (dalla prossima corsa in poi). ⚠️ Ogni voce si ripubblica ogni volta che la scegli: non riselezionare quelle già uscite, o compaiono i doppioni. Codice: `ripubblica.py` (uguale nei tre repository); in `instagram.py` le voci passano da `cfg.SOLO_REEL`.

## Podcast (allegato alla mail)

Ogni venerdì, prima della mail, si genera il podcast della settimana: una voce, circa due minuti, come quello di EM Weekly Digest. Parte **allegato alla mail degli iscritti** come video MP4 (copertina, le schede degli articoli che scorrono mentre se ne parla, sottotitoli; in coda la locandina del corso NIV con l'invito a voce, la schermata della pagina di iscrizione per 5 secondi con «Vuoi ricevere la newsletter per mail? Registrati alla nostra pagina!» e i loghi), o come MP3 se il video supera `MAIL_MAX_MB` (15 MB). Nella mail compare la riga «Podcast».

**Controllo della voce (Gemini).** Se Gemini legge ad alta voce le note di regia (`PODCAST_GEMINI_STILE`), il blocco si rigenera con il solo testo, senza istruzioni; se Gemini dice qualcosa prima del testo (istruzioni lette), quel pezzo si taglia dai tempi delle parole; se succede in tutti i tentativi, o se il parlato complessivo è troppo diverso dal copione (media dei blocchi, o anche un solo blocco, sotto `PODCAST_SOGLIA_MINIMA` = 0,75, o una sola sezione sotto `PODCAST_SOGLIA_SEZIONE` = 0,60), la voce si scarta: NIV manda la mail senza podcast e arriva l'avviso. Prima della normalizzazione la voce passa da un filtro passa-alto e da una riduzione del rumore (`PODCAST_PULIZIA`). Poi si tolgono i lampi di rumore (soffi a banda larga forti come la voce, come quello a 1:31 del podcast NIV del 13/11) e gli schiocchi isolati alle giunture dei blocchi: diventano silenzio, la durata non cambia (`silenzia_rumori`).

- **Codice:** `podcast.py` è lo stesso file di newsletter-ps e newsletter-pocus (copia identica: se lo modifichi, modificalo in tutti e tre). Testi e limiti sono nel blocco «PODCAST SETTIMANALE» di `config.py` (`PODCAST_INTRO`, `PODCAST_PROMPT`, `PODCAST_TITOLO`, `PODCAST_TEMA`...).
- **Passi:** copione scritto da Claude e controllato (ogni numero deve stare nell'abstract o nella sintesi), voce Gemini TTS, verifica con Whisper, MP3 e video. Le schede del video sono quelle essenziali di Instagram.
- **Secret:** `GEMINI_API_KEY` (lo stesso di newsletter-ps). Senza, o se qualcosa fallisce, la mail parte **senza** podcast e arriva l'avviso per email («Podcast non generato»). Se l'invio con l'allegato fallisce, la mail si rispedisce senza.
- **Spegnerlo:** variabile `PODCAST=0`.
- **Telegram:** dopo i messaggi della newsletter il podcast va anche sul canale Telegram (`telegram_podcast.py`, uguale in POCUS e NIV): il video, che si guarda nell'app, o l'MP3 se il video supera i 49 MB che un bot può caricare. Testo in `TELEGRAM_PODCAST_TESTO`; `TELEGRAM_PODCAST = False` lo spegne. Non parte nelle prove (`dry_run`, `solo_podcast`, `solo_instagram`).
- **Instagram:** dopo il carosello e il Reel delle schede esce un Reel con l'estratto del podcast (60-90 s, poi i saluti sui loghi), come in EM; didascalia `IG_PODCAST_INTESTAZIONE`. `IG_REEL_PODCAST = False` lo spegne. Nella corsa `solo_instagram` il podcast non si genera, quindi niente Reel del podcast.
- **Solo podcast:** Actions → NIV Weekly Digest → *Run workflow* → spunta **solo_podcast**. Fa selezione e sintesi come una corsa vera, genera il podcast e manda la mail col podcast allegato **solo a te** (secret `AVVISI_EMAIL`; se manca, la casella `GMAIL_USER`), con l'oggetto «[Prova podcast]». Niente iscritti, Telegram o social, nessun avviso. Il podcast è anche nell'artifact, cartella `podcast/`. Costa una corsa di Claude e di Gemini.
- **Prova:** il run con `dry_run` genera il podcast senza inviare nulla; lo trovi nell'artifact, cartella `podcast/`.
- **Musica:** con `musica/podcast.mp3` nel repo, tappeto sotto la voce e credito nella riga della mail.

**Reel delle schede.** Subito dopo il carosello esce un Reel 9:16 con le stesse diapositive, una dopo
l'altra: 3 s la copertina, da 5 a 8 s ogni scheda (secondo le parole da leggere), 4 s ogni locandina.
Le diapositive stanno in un riquadro 4:5 sotto i 240 px di sopra, che l'app copre col profilo. Senza
musica: se esiste il file `IG_MUSICA` (`musica/sottofondo.mp3` nel repo), viene messo sotto, a volume
basso e con dissolvenza finale. Va scelta una traccia senza diritti d'autore e con licenza che consenta
l'uso commerciale. `IG_REEL_SCHEDE = False` in `config.py` spegne il Reel.
Il Reel si carica con l'upload «resumable» dell'API (`rupload.facebook.com`), senza indirizzi pubblici.
Non è stato provato con l'API reale (nei test è simulata): se il primo Reel non esce, nel log cerca
«Instagram: Reel non pubblicato». Se Instagram non riesce a elaborare il video (`ProcessingFailedError`), il Reel si riprova una volta con un contenitore nuovo dopo 30 s; la pubblicazione non si ripete mai, quindi niente doppioni. Il log dice in che fase è fallito (creazione, caricamento, elaborazione, pubblicazione). Se i tre tentativi del caricamento diretto falliscono, il Reel si riprova **da un indirizzo pubblico**: il file sta pochi minuti come allegato di una release temporanea del repository (`reel-temp-…`, cancellata subito dopo, anche se Instagram rifiuta) e Instagram lo scarica da lì (serve `contents: write` nel workflow, già impostato; si spegne con la variabile `REEL_URL_GITHUB=0`). Se anche questa fallisce, ultimo tentativo dall'indirizzo del video su Facebook. Il log riporta il motivo dettagliato di Meta («stato del contenitore …», codice 2207076 = caricamento fallito lato Meta, non documentato).

**Post su X.** Dopo il Reel su Instagram e su Facebook, il Reel delle schede esce anche su X (`x_social.py`): un post con il video e un testo breve (titolo e settimana, tre hashtag, niente link: X fa pagare di più i post con link). Account unico per tutte e tre le newsletter. Servono quattro secret del repo, le chiavi dell'app X con permesso di scrittura (autenticazione OAuth 1.0a, chiavi che non scadono): `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN`, `X_ACCESS_SECRET`. Senza, X viene saltato senza errori. X addebita ogni post sui crediti dell'app (circa 0,015 $ per un post senza link, secondo il listino del 2026: da verificare su developer.x.com); a crediti finiti il post non esce e il log riporta l'errore. `X_REEL = False` in `config.py` lo spegne; `X_HASHTAG` e `X_INVITO` cambiano hashtag e riga d'invito. Non parte con `solo_instagram`; in `dry_run` il testo finisce in `instagram/testo-x.txt`. Non provato con l'API reale (nei test è simulata): se il post non esce, nel log cerca «X: post non pubblicato».

**Prova dell'invio su Instagram.** Per provare solo Instagram, senza mail, Telegram o Facebook: Actions → il workflow → *Run workflow* → spunta **solo_instagram** (e lascia spenti gli altri). Il run fa la selezione e la sintesi come una corsa vera, poi pubblica davvero su Instagram il carosello e il Reel, con la didascalia di sempre (serve anche a recuperare un'uscita mancata; se era solo una prova, i post vanno cancellati a mano dall'app). Serve che `IG_USER_ID`, `IG_PAGE_TOKEN` e `FB_PAGE_ID` siano nei secret. Il run risulta riuscito se il carosello è uscito; se il Reel non esce, nel log compare «Instagram: Reel non pubblicato». Variabile: `SOLO_INSTAGRAM`.

Serve un account Instagram **Business o Creator collegato alla Pagina Facebook**, e tre secret del repo:
`FB_PAGE_ID`, `FB_PAGE_TOKEN` (il token deve avere i permessi `instagram_basic`,
`instagram_content_publish` e `pages_read_engagement`) e `IG_USER_ID` (l'ID dell'account Instagram).
Facoltativo: `IG_PAGE_TOKEN`, un token solo per Instagram; se c'è si usa quello e `FB_PAGE_TOKEN`
(i post Facebook) non va toccato, altrimenti Instagram usa `FB_PAGE_TOKEN`.
Senza `IG_USER_ID` non succede nulla; `IG_ABILITATO=0` lo spegne. Le diapositive passano dalla Pagina
come foto **non pubblicate** (Instagram scarica da lì l'indirizzo pubblico): nulla compare su Facebook.
Un errore Instagram non blocca mai l'invio. Con `dry_run` non si chiama nessuna API: diapositive, Reel (`reel-schede.mp4`) e didascalia finiscono nell'artefatto del run (cartella `instagram/`). Il codice sta in `instagram.py`.

## Invio con l'API di Gmail (preparato, non attivo)

`gmail_api.py` spedisce la newsletter con l'API di Gmail (OAuth) invece che con l'SMTP e la password app. **Nessuna newsletter lo usa ancora**: serve se Google continua a chiudere il login SMTP dai server di GitHub, oppure per spedire da un altro account (`areacriticaprontosoccorso@gmail.com`). Solo libreria standard, nessuna dipendenza nuova.

Per attivarlo, una sola volta, sul computer:

1. Nella Google Cloud Console abilita la **Gmail API**, porta la schermata di consenso OAuth in **Produzione** (in «Test» il token scade dopo 7 giorni) e scarica il JSON di un ID client «App desktop» (va bene lo stesso di YouTube).
2. Esegui `python gmail_autorizza.py client_secret.json` e accedi con l'account che deve spedire: lo script controlla che sia quello giusto e stampa tre valori.
3. Salvali come secret del repository: `GMAIL_OAUTH_CLIENT_ID`, `GMAIL_OAUTH_CLIENT_SECRET`, `GMAIL_OAUTH_REFRESH_TOKEN`.
4. Prova: `python gmail_api.py --prova tuo@indirizzo.it` (con i tre secret nell'ambiente).

Limiti: circa 500 destinatari al giorno per un account @gmail.com; il mittente visto dagli iscritti diventa quell'account; se cambia la sua password Google revoca il token e va rifatto il passo 2 (il log dice «invalid_grant»). Copia identica in newsletter-pocus e Newsletter-NIV (EM spedisce gia' con il suo token OAuth).

## YouTube

Ogni venerdì escono su YouTube il **podcast completo** e due **Shorts**: le schede degli articoli e l'estratto del podcast (gli stessi Reel di Instagram). Moduli: `youtube.py` (caricamento con la YouTube Data API v3, solo libreria standard) e `youtube_autorizza.py` (si usa una volta sola). Sono uguali nei tre repository; si spegne con `YT_ABILITATO = False` in `config.py`. Titoli e tag: `YT_TITOLI`, `YT_TAGS`, `YT_PRIVACY` (predefinita `public`). Se i secret mancano, YouTube viene saltato in silenzio. Un errore compare nel log come `[ERROR] YouTube: ...` e quindi nell'email di avviso, senza fermare il resto.

**Da fare una volta sola.**
1. Google Cloud Console (va bene il progetto di Gmail) → *API e servizi* → *Libreria* → abilita **YouTube Data API v3**.
2. *Schermata consenso OAuth* → stato **In produzione** (in «Test» il token scade dopo 7 giorni, come per Gmail).
3. *Credenziali* → *ID client OAuth* → tipo **App desktop** → scarica il JSON.
4. Sul tuo computer: `pip install google-auth-oauthlib`, poi `python youtube_autorizza.py client_secret.json`; accedi con l'account proprietario del **canale** YouTube. Lo script stampa `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN`.
5. Salvali come secret in Settings → Secrets and variables → Actions.

**Limiti.**
- **Video privati.** Un progetto Google non verificato da YouTube ha i video caricati dall'API *bloccati come privati*. Il log lo segnala dopo ogni caricamento («il video è PRIVATE invece di PUBLIC»). Per sbloccarli si compila il modulo *YouTube API Services Audit* (si cerca con questo nome nella documentazione di YouTube); nel frattempo si rendono pubblici a mano da YouTube Studio.
- **Quota.** Ogni caricamento costa 1600 unità su 10.000 al giorno: circa 6 video al giorno. Il venerdì sono 3 video (4800 unità).
- **Shorts.** Un Short è un video verticale fino a 3 minuti: i Reel (9:16) lo sono e portano `#Shorts` in descrizione. Il podcast completo esce come video normale, con la dichiarazione «contenuto generato con IA» (voce sintetica).
- **Ripubblicare.** Le voci `yt_schede`, `yt_podcast`, `yt_completo` si scelgono anche nell'opzione *ripubblica_cosa*; come per le altre, ogni voce scelta viene ripubblicata (doppioni se già uscita).

## LinkedIn (profilo personale)

Il **podcast completo** esce anche sul tuo profilo LinkedIn, con lo stesso testo dei Reel e la nota «Voce generata con intelligenza artificiale». Moduli: `linkedin.py` (Videos API e Posts API, solo libreria standard) e `linkedin_autorizza.py`, uguali nei tre repository. Si spegne con `LI_ABILITATO = False`; senza i secret LinkedIn viene saltato. Nella ripubblicazione la voce è `li_podcast`.

**Da fare una volta.**
1. Su https://www.linkedin.com/developers/apps → *Create app*. Va associata a una pagina LinkedIn di cui sei amministratore; pubblica comunque sul tuo profilo.
2. Scheda *Products*: aggiungi **Share on LinkedIn** e **Sign In with LinkedIn using OpenID Connect**. Sono self-serve, senza revisione.
3. Scheda *Auth*: in *Authorized redirect URLs* aggiungi `http://localhost:8765/callback`; copia *Client ID* e *Primary Client Secret*.
4. Sul tuo computer: `python linkedin_autorizza.py CLIENT_ID CLIENT_SECRET` (nessuna libreria da installare). Accedi a LinkedIn nel browser e consenti. Lo script stampa `LINKEDIN_TOKEN`, `LINKEDIN_AUTORE`, `LINKEDIN_SCADENZA`.
5. Salvali come secret **dell'organizzazione** (areacriticaprontosoccorso → *Settings* → *Secrets and variables* → *Actions*), così valgono per i tre repository.

**Ogni due mesi.** Il token di LinkedIn dura 60 giorni e, per le app non approvate da LinkedIn, non si rinnova da solo. Dieci giorni prima della scadenza arriva l'**avviso per email**: rifai il punto 4 e aggiorna `LINKEDIN_TOKEN` e `LINKEDIN_SCADENZA`. Se il token scade, LinkedIn viene saltato (con avviso) e il resto esce normalmente.
