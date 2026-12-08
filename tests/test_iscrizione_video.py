"""Podcast: la pagina di iscrizione dopo le locandine, con il suo invito parlato."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

RADICE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RADICE)
import config as cfg  # noqa: E402
import podcast  # noqa: E402


class Chiusura(unittest.TestCase):
    def test_ordine_delle_frasi_e_tempi(self):
        testo, n_corsi, n_saluti = podcast.chiusura_podcast(True)
        corsi, iscr = cfg.PODCAST_CHIUSURA_CORSI, cfg.PODCAST_CHIUSURA_ISCRIZIONE
        self.assertLess(testo.index(corsi), testo.index(iscr))
        self.assertTrue(testo.endswith(iscr + " " + cfg.PODCAST_CHIUSURA_SALUTI))
        tempi = [(w, float(i), i + 1.0) for i, w in enumerate(testo.split())]
        n_iscr = len(iscr.split())
        t_iscr = podcast.inizio_invito_iscrizione(tempi, n_saluti, 0, len(tempi), testo)
        t_corsi = podcast.inizio_invito_corsi(tempi, n_corsi, n_saluti + n_iscr, 0, len(tempi), testo)
        self.assertEqual(testo.split()[int(t_iscr)], "Vuoi")
        self.assertEqual(testo.split()[int(t_corsi)], "Sei")

    def test_senza_corsi_resta_l_invito_a_iscriversi(self):
        testo, n_corsi, _ = podcast.chiusura_podcast(False)
        self.assertEqual(n_corsi, 0)
        self.assertIn(cfg.PODCAST_CHIUSURA_ISCRIZIONE, testo)


@unittest.skipUnless(shutil.which("ffmpeg"), "serve ffmpeg")
class Montaggio(unittest.TestCase):
    def test_locandina_pagina_loghi(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cfg, "PODCAST_DIR", d), \
             mock.patch.object(podcast, "genera_locandine_corsi", lambda f, _: f):
            def immagine(nome, colore):
                f = os.path.join(d, nome)
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                                f"color={colore}:s=1080x1350", "-frames:v", "1", f], check=True)
                return f
            cop, loc = immagine("c.png", "red"), immagine("l.png", "green")
            pag, loghi = immagine("p.png", "blue"), immagine("g.png", "white")
            mp3 = os.path.join(d, "a.mp3")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                            "anullsrc=r=44100", "-t", "30", mp3], check=True)
            podcast.genera_video(mp3, [(0, 5), (5, 10), (10, 30)], [cop], cop,
                                 os.path.join(d, "v.mp4"), locandine=[loc, loghi], loghi=loghi,
                                 inizio_corsi=16.0, iscrizione=pag, inizio_iscrizione=20.0)
            righe = open(os.path.join(d, "diapositive.txt")).read().splitlines()
        coppie = [(os.path.basename(righe[i][6:-1]), float(righe[i + 1].split()[1]))
                  for i in range(0, len(righe) - 1, 2)]
        self.assertEqual(coppie[-3:], [("locandina-1.png", 4.0), ("p.png", 5.0), ("locandina-2.png", 5.0)])


if __name__ == "__main__":
    unittest.main()
