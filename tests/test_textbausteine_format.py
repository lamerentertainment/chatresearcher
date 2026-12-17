"""Hin-und-zurück-Test der Textdarstellung an allen importierten Bausteinen (ohne Firestore)."""
import json
from pathlib import Path

import pytest

from app.textbausteine import absaetze_zu_text, text_zu_absaetze

QUELLE = Path(__file__).resolve().parents[2] / "krg-textbausteine" / "data" / "bausteine.json"


def _vereinheitlicht(absaetze):
    """Leere Textteile weg, benachbarte gleich ausgezeichnete Teile zusammen, Leerschläge wie im Parser."""
    out = []
    for a in absaetze:
        inhalt = []
        teile = []
        for p in a["inhalt"]:  # Leerraum am Rand ausgezeichneter Teile gilt als unausgezeichnet
            if "t" in p and len(p) > 1 and p["t"].strip():
                t = p["t"]
                kern = t.strip()
                teile += [{"t": t[: len(t) - len(t.lstrip())]}, {**p, "t": kern}, {"t": t[len(t.rstrip()):]}]
            else:
                teile.append(p)
        for p in teile:
            p = {k: v for k, v in p.items() if v is not False}
            if "t" in p:
                if not p["t"].strip():  # Auszeichnung auf reinem Leerraum ist bedeutungslos
                    p = {"t": p["t"]}
                if inhalt and "t" in inhalt[-1] and set(inhalt[-1]) == set(p):
                    inhalt[-1]["t"] += p["t"]
                    continue
            inhalt.append(dict(p))
        if inhalt and "t" in inhalt[0]:
            inhalt[0]["t"] = inhalt[0]["t"].lstrip()
        if inhalt and "t" in inhalt[-1]:
            inhalt[-1]["t"] = inhalt[-1]["t"].rstrip()
        out.append([p for p in inhalt if not ("t" in p and p["t"] == "")])
    return out


@pytest.mark.skipif(not QUELLE.exists(), reason="krg-textbausteine nicht ausgecheckt")
def test_alle_bausteine_hin_und_zurueck():
    bausteine = json.loads(QUELLE.read_text())["bausteine"]
    geprueft = 0
    for b in bausteine:
        if any(a["typ"] == "tabelle" for a in b["absaetze"]):
            continue
        zurueck = text_zu_absaetze(absaetze_zu_text(b["absaetze"]))
        assert _vereinheitlicht(zurueck) == _vereinheitlicht(b["absaetze"]), b["kuerzel"]
        geprueft += 1
    assert geprueft > 90


def test_platzhalter_und_auszeichnung():
    a = text_zu_absaetze("Die {wahl: der | die} Beschuldigte {feld: Name} **fett** und *kursiv* __u__ {lücke}.\n\nZweiter")
    assert len(a) == 2
    inhalt = a[0]["inhalt"]
    assert {"wahl": ["der", "die"]} in inhalt
    assert {"feld": "Name"} in inhalt
    assert {"luecke": ""} in inhalt
    assert {"t": "fett", "b": True} in inhalt
    assert {"t": "kursiv", "i": True} in inhalt


def test_offene_auszeichnung_und_tabelle_abgelehnt():
    with pytest.raises(ValueError):
        text_zu_absaetze("**nicht zu")
    with pytest.raises(ValueError):
        text_zu_absaetze("[TABELLE – nur lesbar]\n| a |")
