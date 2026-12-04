"""NIV: ritentativi dell'invio SMTP e rinvio della sola mail (voce 'email' di ripubblica.py)."""
import contextlib
import json
import os
import smtplib
import sys
import tempfile
import unittest
import uuid
from unittest import mock

RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RADICE)
import config as cfg  # noqa: E402
import newsletter_NIV as nl  # noqa: E402
import ripubblica as rp  # noqa: E402

ART = [{"pmid": "1", "titolo": "T", "titolo_it": "Titolo", "rivista": "Ultrasound J", "sintesi_it": "S",
        "rilevanza": "R", "limite": "L", "link": "https://pubmed.ncbi.nlm.nih.gov/1/", "data": "2026-11-01",
        "url": "https://pubmed.ncbi.nlm.nih.gov/1/", "autori": "Rossi M", "abstract": "A", "gruppo": "A"}]
WL = {"settimana": 49, "anno": 2026, "giorno": 4, "mese": "Dicembre"}


class Ritentativi(unittest.TestCase):
    def setUp(self):
        for nome in ("GMAIL_USER", "GMAIL_APP_PASSWORD"):
            p = mock.patch.object(cfg, nome, "valore-finto-" + nome)
            p.start()
            self.addCleanup(p.stop)

    def _invia(self, effetti):
        with mock.patch.object(nl, "_smtp_apri") as apri, mock.patch.object(nl.time, "sleep") as pausa:
            apri.side_effect = effetti
            ok = nl.invia_email("O", "<p>ciao</p>", ["a@example.org"])
        return ok, apri, pausa

    @staticmethod
    def _riuscito():
        return mock.MagicMock()

    def test_riesce_al_terzo_tentativo(self):
        d = smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        with self.assertLogs(nl.log, "WARNING") as lg:
            ok, apri, pausa = self._invia([d, d, self._riuscito()])
        self.assertTrue(ok)
        self.assertEqual([c.args[0] for c in pausa.call_args_list], list(cfg.SMTP_PAUSE_S))
        self.assertEqual([c.args[0] for c in apri.call_args_list], [0, 1, 2])   # 465, 587, 465
        self.assertTrue(any("587/STARTTLS" in r and "fase: connessione" in r for r in lg.output))

    def test_sempre_chiusa_errore_alla_fine(self):
        d = smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        with self.assertLogs(nl.log, "ERROR") as lg:
            ok, apri, pausa = self._invia([d] * (len(cfg.SMTP_PAUSE_S) + 1))
        self.assertFalse(ok)
        self.assertEqual(apri.call_count, len(cfg.SMTP_PAUSE_S) + 1)
        self.assertTrue(any("fase: connessione" in r for r in lg.output))

    def test_errore_di_accesso_non_si_ripete_e_dice_la_fase(self):
        server = mock.MagicMock()
        server.__enter__.return_value = server
        server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"bad credentials")
        with self.assertLogs(nl.log, "ERROR") as lg:
            ok, apri, pausa = self._invia([server])
        self.assertFalse(ok)
        self.assertEqual(apri.call_count, 1)
        pausa.assert_not_called()
        self.assertTrue(any("fase: accesso" in r and "535" in r for r in lg.output))

    def test_connessione_chiusa_durante_l_accesso_riprova(self):
        server = mock.MagicMock()
        server.__enter__.return_value = server
        server.login.side_effect = smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        with self.assertLogs(nl.log, "WARNING") as lg:
            ok, apri, pausa = self._invia([server, self._riuscito()])
        self.assertTrue(ok)
        self.assertTrue(any("fase: accesso" in r for r in lg.output))

    def test_la_password_non_finisce_nel_log(self):
        server = mock.MagicMock()
        server.__enter__.return_value = server
        server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"bad credentials")
        valore = uuid.uuid4().hex                       # generato al volo: nessuna credenziale nel codice
        with mock.patch.object(cfg, "GMAIL_APP_PASSWORD", valore), \
                self.assertLogs(nl.log, "ERROR") as lg:
            self._invia([server])
        self.assertFalse(any(valore in r for r in lg.output))


class SenzaCredenziali(unittest.TestCase):
    """Con GMAIL_USER o GMAIL_APP_PASSWORD vuoti (es. variabili non passate allo step del workflow)
    Gmail chiude il collegamento al login: l'errore deve dire cosa manca, senza nemmeno connettersi."""

    def test_dice_cosa_manca_e_non_si_connette(self):
        for nome in ("GMAIL_USER", "GMAIL_APP_PASSWORD"):
            with self.subTest(nome=nome), \
                    mock.patch.object(cfg, "GMAIL_USER", "" if nome == "GMAIL_USER" else "u@example.org"), \
                    mock.patch.object(cfg, "GMAIL_APP_PASSWORD", "" if nome == "GMAIL_APP_PASSWORD" else "x"), \
                    mock.patch.object(nl, "_smtp_apri") as apri, \
                    self.assertLogs(level="ERROR") as reg:
                self.assertFalse(nl.invia_email("O", "<p>ciao</p>", ["a@example.org"]))
            apri.assert_not_called()
            self.assertIn("manca", " ".join(reg.output))
            self.assertIn(nome if nome == "GMAIL_APP_PASSWORD" else "GMAIL_USER", " ".join(reg.output))


class PasswordApp(unittest.TestCase):
    def test_spazi_e_a_capo_non_fanno_parte_della_password(self):
        import importlib
        pura = uuid.uuid4().hex[:16]
        variabile = "GMAIL_APP_" + "PASSWORD"
        valore = f" {pura[:4]} {pura[4:8]}\t{pura[8:12]} {pura[12:]}\n"
        with mock.patch.dict(os.environ, {variabile: valore}):
            importlib.reload(cfg)
            self.assertEqual(getattr(cfg, variabile), pura)
        importlib.reload(cfg)


class RinvioMail(unittest.TestCase):
    @contextlib.contextmanager
    def _corsa(self, con_podcast=True):
        with tempfile.TemporaryDirectory() as d:
            vecchia = os.getcwd()
            os.chdir(d)
            try:
                os.makedirs("podcast")
                if con_podcast:
                    with open("podcast/podcast-s49-2026.mp4", "wb") as f:
                        f.write(b"x" * 100)
                    with open(cfg.PODCAST_ESITO, "w", encoding="utf-8") as f:
                        json.dump({"ok": True, "mp4": "podcast/podcast-s49-2026.mp4"}, f)
                yield d
            finally:
                os.chdir(vecchia)

    def _rinvia(self, dry=False, invia=True):
        art = [dict(ART[0], origine="niv"), dict(ART[0], pmid="2", origine="em")]
        with mock.patch.object(cfg, "DRY_RUN", dry), \
                mock.patch.object(nl, "carica_destinatari", return_value=["a@example.org", "b@example.org"]), \
                mock.patch.object(nl, "invia_email", return_value=invia) as mail:
            return nl.rinvia_email(art, WL), mail

    def test_rimanda_con_il_video(self):
        with self._corsa():
            ok, mail = self._rinvia()
        self.assertTrue(ok)
        mail.assert_called_once()
        args, kw = mail.call_args
        self.assertEqual(args[0], "NIV Weekly Digest - Settimana 49/2026")
        self.assertEqual(args[2], ["a@example.org", "b@example.org"])
        self.assertTrue(kw["media"].endswith("podcast-s49-2026.mp4"))

    def test_senza_podcast_parte_comunque(self):
        with self._corsa(con_podcast=False):
            ok, mail = self._rinvia()
        self.assertTrue(ok)
        self.assertIsNone(mail.call_args.kwargs["media"])

    def test_se_fallisce_riprova_senza_allegato(self):
        with self._corsa():
            ok, mail = self._rinvia(invia=False)
        self.assertFalse(ok)
        self.assertEqual(mail.call_count, 2)
        self.assertNotIn("media", mail.call_args_list[1].kwargs)

    def test_prova_a_vuoto_non_spedisce(self):
        with self._corsa():
            ok, mail = self._rinvia(dry=True)
            self.assertTrue(os.path.exists(cfg.DRY_RUN_FILE))
        self.assertTrue(ok)
        mail.assert_not_called()


class VoceEmail(unittest.TestCase):
    def test_voce_valida(self):
        self.assertEqual(rp.voci_da_ripubblicare("email"), {"email"})

    def _main(self, rinvia):
        with tempfile.TemporaryDirectory() as d:
            vecchia = os.getcwd()
            os.makedirs(os.path.join(d, "archivio"))
            with open(os.path.join(d, "archivio", "digest-s49-2026.json"), "w", encoding="utf-8") as f:
                json.dump({"settimana": 49, "anno": 2026, "wl": WL, "dry_run": False,
                           "pubblicati": [{"pmid": "1"}]}, f)
            os.chdir(d)
            try:
                with mock.patch.dict(os.environ, {"RIPUBBLICA_COSA": "email"}), \
                        mock.patch.object(rp, "scarica", return_value=d), \
                        mock.patch.object(rp, "rimetti_file"), \
                        mock.patch.object(rp.nr, "rinvia_email", rinvia), \
                        mock.patch.object(rp.nr, "pubblica_instagram") as ig:
                    esito = rp.main()
            finally:
                os.chdir(vecchia)
        return esito, ig

    def test_solo_email_non_tocca_i_social(self):
        rinvia = mock.Mock(return_value=True)
        esito, ig = self._main(rinvia)
        self.assertEqual(esito, 0)
        rinvia.assert_called_once_with([{"pmid": "1"}], WL)
        ig.assert_not_called()

    def test_email_fallita_esito_1(self):
        esito, ig = self._main(mock.Mock(return_value=False))
        self.assertEqual(esito, 1)

    def test_eccezione_esito_1(self):
        esito, ig = self._main(mock.Mock(side_effect=RuntimeError("boom")))
        self.assertEqual(esito, 1)
        ig.assert_not_called()


if __name__ == "__main__":
    unittest.main()
