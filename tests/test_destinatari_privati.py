"""NIV: i destinatari vengono dal KV privato di Cloudflare quando ISCRITTI_URL/ISCRITTI_TOKEN sono impostati,
altrimenti da subscribers.json come prima; mai l'elenco vecchio se lo scarico fallisce; il log senza indirizzi."""
import os
import sys
import unittest
from unittest import mock

RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RADICE)
import iscritti  # noqa: E402
import newsletter_NIV as nl  # noqa: E402

KV = {"ISCRITTI_URL": "https://worker.example", "ISCRITTI_TOKEN": "token-finto"}
FILE_VECCHIO = "vecchio.solo.nel.file@example.org"


def _fissi():
    return nl.carica_destinatari.__globals__.get("DESTINATARI_FISSI") or ["francesco.panero@aslcittaditorino.it"]


class DestinatariPrivati(unittest.TestCase):
    def test_con_kv_usa_gli_iscritti_senza_leggere_il_file(self):
        with mock.patch.dict(os.environ, KV), \
             mock.patch.object(iscritti, "scarica_iscritti", return_value=["a@example.org", "b@example.org"]), \
             mock.patch("builtins.open", side_effect=AssertionError("subscribers.json non va letto")):
            r = nl.carica_destinatari()
        self.assertIn("a@example.org", r)
        self.assertIn("b@example.org", r)
        self.assertEqual(len(r), len({e.lower() for e in r}))
        self.assertIn("francesco.panero@aslcittaditorino.it", [e.lower() for e in r])

    def test_scarico_fallito_solo_fissi_e_errore_nel_log(self):
        with mock.patch.dict(os.environ, KV), \
             mock.patch.object(iscritti, "scarica_iscritti", side_effect=iscritti.IscrittiNonDisponibili("HTTP 401")), \
             mock.patch("builtins.open", side_effect=AssertionError("subscribers.json non va letto")):
            with self.assertLogs(level="ERROR") as cm:
                r = nl.carica_destinatari()
        self.assertTrue(any("Iscritti non scaricati" in m for m in cm.output))
        self.assertNotIn("a@example.org", r)
        self.assertEqual(len(r), len(_fissi()))

    def test_senza_variabili_si_usa_ancora_il_file(self):
        with mock.patch.dict(os.environ, {}, clear=False) as amb:
            amb.pop("ISCRITTI_URL", None)
            amb.pop("ISCRITTI_TOKEN", None)
            with mock.patch.object(iscritti, "scarica_iscritti", side_effect=AssertionError("rete")):
                r = nl.carica_destinatari()
        self.assertIn("francesco.panero@aslcittaditorino.it", [e.lower() for e in r])

    def test_il_log_non_contiene_indirizzi(self):
        with mock.patch.dict(os.environ, KV), \
             mock.patch.object(iscritti, "scarica_iscritti", return_value=["segreto.uno@example.org"]):
            with self.assertLogs(level="INFO") as cm:
                nl.carica_destinatari()
        self.assertFalse(any("@" in m for m in cm.output), cm.output)


class Workflow(unittest.TestCase):
    def test_il_workflow_passa_le_due_variabili(self):
        cartella = os.path.join(RADICE, ".github", "workflows")
        for nome in os.listdir(cartella):
            if not nome.startswith("newsletter"):
                continue
            with open(os.path.join(cartella, nome), encoding="utf-8") as f:
                testo = f.read()
            self.assertIn("ISCRITTI_URL: ${{ vars.ISCRITTI_URL }}", testo)
            self.assertIn("ISCRITTI_TOKEN: ${{ secrets.ISCRITTI_TOKEN }}", testo)
            if nome == "newsletter_NIV.yml":
                # l'invio e il rinvio della mail (rimanda_email, rigenera_podcast) leggono entrambi i destinatari
                self.assertEqual(testo.count("ISCRITTI_TOKEN: ${{ secrets.ISCRITTI_TOKEN }}"), 2)


if __name__ == "__main__":
    unittest.main()
