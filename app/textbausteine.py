"""
Direkter Zugriff auf die Textbausteine KRG (App krg-textbausteine.web.app).

Die Bausteine liegen in der Firestore-Standard-DB des Projekts batch-anon
(Sammlung «bausteine», Versionen in «bausteine/{id}/versionen/v{n}»,
Varianten in «bausteine/{id}/varianten/{vid}»). Der chatresearcher läuft im
selben Projekt und greift mit seinem Dienstkonto zu. Die Firestore-Regeln
gelten dabei nicht (Admin-Zugriff); deshalb bildet speichere() die Regeln der
App nach: Version genau +1, unveränderliche Kopie in /versionen im selben
Schreibvorgang, Konfliktprüfung gegen die gelesene Version, kein Löschen.

Textdarstellung für das Modell (hin und zurück verlustfrei):
  Absätze durch Leerzeile getrennt
  {wahl: der | die}   Auswahl          {feld: die Busse}   Ausfüllfeld
  {lücke}             Lücke            **fett**  *kursiv*  __unterstrichen__
Bausteine mit Tabellen können gelesen, aber nicht gespeichert werden.
"""
from __future__ import annotations

import os
import re
import unicodedata
from datetime import datetime, timezone

from google.cloud import firestore

APP_URL = "https://krg-textbausteine.web.app"
GRUPPEN = ["StGB AT", "StGB BT", "StPO", "BetmG", "AIG", "SVG"]
AUTOR = "chatresearcher (KI-Assistent)"

_client: firestore.AsyncClient | None = None


def _db() -> firestore.AsyncClient:
    global _client
    if _client is None:
        _client = firestore.AsyncClient(
            project=os.getenv("TEXTBAUSTEINE_PROJECT") or None,
            database=os.getenv("TEXTBAUSTEINE_DATABASE") or "(default)",
        )
    return _client


# ---------------------------------------------------------------- Text <-> absaetze

def _teil_zu_text(p: dict) -> str:
    if "wahl" in p:
        return "{wahl: " + " | ".join(p["wahl"]) + "}"
    if "feld" in p:
        return "{feld: " + p["feld"] + "}"
    if "luecke" in p:
        return "{lücke: " + p["luecke"] + "}" if p["luecke"] else "{lücke}"
    t = p.get("t", "")
    if not t.strip():
        return t
    # Auszeichnung nur um den Kern, Leerzeichen aussen lassen (sonst bricht ** am Rand)
    kern = t.strip()
    links = t[: len(t) - len(t.lstrip())]
    rechts = t[len(t.rstrip()):]
    if p.get("u"):
        kern = f"__{kern}__"
    if p.get("i"):
        kern = f"*{kern}*"
    if p.get("b"):
        kern = f"**{kern}**"
    return links + kern + rechts


def absaetze_zu_text(absaetze: list) -> str:
    teile = []
    for a in absaetze:
        if a.get("typ") == "tabelle":
            zeilen = []
            for z in a.get("zeilen", []):
                zellen = [" ".join("".join(_teil_zu_text(p) for p in c_abs["inhalt"]) for c_abs in c["absaetze"]) for c in z["zellen"]]
                zeilen.append("| " + " | ".join(zellen) + " |")
            teile.append("[TABELLE – nur lesbar]\n" + "\n".join(zeilen))
        else:
            teile.append("".join(_teil_zu_text(p) for p in a.get("inhalt", [])))
    return "\n\n".join(teile)


_TOKEN = re.compile(r"\{(wahl|feld|lücke|luecke)(?::\s*(.*?))?\}|\*\*|__|\*", re.S)


def _absatz_aus_text(text: str) -> dict:
    inhalt: list[dict] = []
    stil = {"b": False, "i": False, "u": False}

    def text_anfuegen(s: str):
        if not s:
            return
        teil = {"t": s, **{k: True for k, v in stil.items() if v}}
        letzter = inhalt[-1] if inhalt else None
        if letzter and "t" in letzter and {k for k in letzter if k != "t"} == {k for k in teil if k != "t"}:
            letzter["t"] += s
        else:
            inhalt.append(teil)

    pos = 0
    for m in _TOKEN.finditer(text):
        text_anfuegen(text[pos:m.start()])
        pos = m.end()
        tok = m.group(0)
        if tok == "**":
            stil["b"] = not stil["b"]
        elif tok == "*":
            stil["i"] = not stil["i"]
        elif tok == "__":
            stil["u"] = not stil["u"]
        else:
            art, wert = m.group(1), (m.group(2) or "").strip()
            if art == "wahl":
                inhalt.append({"wahl": [w.strip() for w in wert.split("|")]})
            elif art == "feld":
                inhalt.append({"feld": wert})
            else:
                inhalt.append({"luecke": wert})
    text_anfuegen(text[pos:])
    if any(stil.values()):
        offen = [n for k, n in (("b", "**"), ("i", "*"), ("u", "__")) if stil[k]]
        raise ValueError(f"Auszeichnung nicht geschlossen: {', '.join(offen)}")
    return {"typ": "absatz", "inhalt": inhalt or [{"t": ""}]}


def text_zu_absaetze(text: str) -> list:
    text = text.replace("\r\n", "\n").strip()
    if "[TABELLE" in text:
        raise ValueError("Tabellen können nicht über den chatresearcher gespeichert werden.")
    # Absatzgrenze = Leerzeile (nur Leerschlag/Tab dazwischen; ein geschützter Leerschlag
    # zwischen zwei Umbrüchen ist ein Zeilenumbruch innerhalb des Absatzes, wie in der App)
    bloecke = [b.strip(" \t\n") for b in re.split(r"\n[ \t]*\n", text) if b.strip()]
    if not bloecke:
        raise ValueError("Der Text ist leer.")
    return [_absatz_aus_text(b) for b in bloecke]


# ---------------------------------------------------------------- Hilfen

def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s)
    return "".join(c for c in s if not unicodedata.combining(c)).replace("\u00a0", " ").lower()


def _datum(ts) -> str:
    if not ts:
        return "–"
    try:
        return ts.astimezone(timezone.utc).strftime("%d.%m.%Y")
    except Exception:
        return str(ts)


def _link(id_: str, vid: str | None = None) -> str:
    return f"{APP_URL}/#/{id_}" + (f"~{vid}" if vid else "")


async def _alle() -> list[tuple[str, dict]]:
    docs = await _db().collection("bausteine").get()
    out = []
    for d in docs:
        b = d.to_dict()
        if b.get("geloescht") or b.get("weiter_zu"):
            continue
        out.append((d.id, b))
    return out


async def _finde_id(kuerzel: str) -> str | None:
    """Dokument-ID zum Kürzel (Dokument-ID oder Feld kuerzel, ohne Gross/Klein)."""
    ref = _db().collection("bausteine").document(kuerzel)
    if (await ref.get()).exists:
        return kuerzel
    k = _norm(kuerzel).replace(" ", "")
    for id_, b in await _alle():
        if _norm(id_) == k or _norm(b.get("kuerzel", "")).replace(" ", "") == k:
            return id_
    return None


def _gesetz_artikel(id_: str, b: dict) -> tuple[str, str] | None:
    """(Gesetz, Artikel) wie «Verwandt» in der App: Feld artikel geht dem Kürzel vor."""
    m = re.match(r"([A-Za-zÄÖÜäöü]+?)(\d+)([a-z]*)$", b.get("kuerzel") or id_)
    if not m:
        return None
    artikel = b.get("artikel") or m.group(2)
    return m.group(1).lower(), re.sub(r"[^0-9]", "", str(artikel)) or str(artikel)


async def _verwandte(id_: str, b: dict) -> list[tuple[str, dict]]:
    schluessel = _gesetz_artikel(id_, b)
    if not schluessel:
        return []
    return sorted(
        [(i, x) for i, x in await _alle() if i != id_ and _gesetz_artikel(i, x) == schluessel],
        key=lambda t: t[0],
    )


# ---------------------------------------------------------------- Werkzeuge

async def suchen(suchbegriff: str = "", gruppe: str = "") -> str:
    # Gruppe nur zum Sortieren, nicht zum Ausschliessen: Bausteine sind nicht immer
    # richtig eingeordnet (z.B. StGB158a stand unter «StGB AT»), ein Filter verlor sie.
    eintraege = await _alle()
    worte = [_norm(w) for w in suchbegriff.split() if w.strip()]
    treffer = []
    for id_, b in eintraege:
        text = absaetze_zu_text(b.get("absaetze", []))
        kopf = _norm(f"{id_} {b.get('kuerzel', '')} {b.get('titel', '')}")
        voll = kopf + " " + _norm(text)
        if worte and not all(w in voll for w in worte):
            continue
        rang = sum(3 if w in kopf else 1 for w in worte) + (1 if gruppe and b.get("gruppe") == gruppe else 0)
        auszug = ""
        if worte:
            n = _norm(text)
            p = n.find(worte[0])
            if p >= 0:
                auszug = " … " + text[max(0, p - 80): p + 160].replace("\n", " ") + " …"
        treffer.append((rang, id_, b, auszug))
    if worte:
        treffer.sort(key=lambda t: (-t[0], t[1]))
    else:
        treffer.sort(key=lambda t: (0 if gruppe and t[2].get("gruppe") == gruppe else 1,
                                    GRUPPEN.index(t[2].get("gruppe")) if t[2].get("gruppe") in GRUPPEN else 99,
                                    t[2].get("ordnung") or 0, t[1]))
    if not treffer:
        return (f"Keine Textbausteine gefunden (Suche «{suchbegriff}»). Alle Wörter müssen vorkommen: "
                "mit weniger oder anderen Wörtern (z.B. nur dem Kürzel «StGB158») nochmals suchen.")
    zeilen = [f"{len(treffer)} Textbaustein(e) in der Sammlung «Textbausteine Strafrecht» ({APP_URL}):"]
    for _, id_, b, auszug in treffer[:60]:
        zeilen.append(
            f"- {id_} – {b.get('titel', '')} [{b.get('gruppe', '')}; Version {b.get('version')}, "
            f"{_datum(b.get('geaendert'))}]{auszug}"
        )
    if len(treffer) > 60:
        zeilen.append(f"… {len(treffer) - 60} weitere; Suche eingrenzen.")
    zeilen.append("Volltext mit textbaustein_lesen(kuerzel).")
    return "\n".join(zeilen)


async def lesen(kuerzel: str) -> str:
    id_ = await _finde_id(kuerzel)
    if not id_:
        return f"Kein Textbaustein mit Kürzel «{kuerzel}». Mit textbausteine_suchen nach Titel oder Stichwort suchen."
    ref = _db().collection("bausteine").document(id_)
    b = (await ref.get()).to_dict()
    if b.get("weiter_zu"):
        return f"«{id_}» ist zusammengeführt mit «{b['weiter_zu']}». Bitte diesen lesen."
    teile = [
        f"Kürzel: {id_}",
        f"Titel: {b.get('titel', '')}",
        f"Gruppe: {b.get('gruppe', '')}",
        f"Version: {b.get('version')} (zuletzt geändert {_datum(b.get('geaendert'))} von {b.get('geaendert_von', '–')})",
        f"Herkunft: {'; '.join(b.get('herkunft') or []) or '–'}",
        f"Link: {_link(id_)}",
    ]
    if b.get("geloescht"):
        teile.append("ACHTUNG: Dieser Baustein ist als gelöscht markiert.")
    teile += ["", "Text:", absaetze_zu_text(b.get("absaetze", []))]

    verwandt = await _verwandte(id_, b)
    if verwandt:
        teile += ["", "Verwandte Bausteine zum selben Artikel (ebenfalls prüfen, ob sie die Frage abdecken):"]
        teile += [f"- {vid} – {vb.get('titel', '')}" for vid, vb in verwandt]

    varianten = await ref.collection("varianten").get()
    aktiv = [(v.id, v.to_dict()) for v in varianten if not v.to_dict().get("geloescht")]
    if aktiv:
        teile += ["", f"Varianten ({len(aktiv)}, nur lesbar):"]
        for vid, v in aktiv:
            teile += [
                "",
                f"Variante «{v.get('kurzname', '')}» (Autor {v.get('autor', '–')}, Version {v.get('version')}, "
                f"{_datum(v.get('geaendert'))}) {_link(id_, vid)}",
            ]
            if v.get("hinweis"):
                teile.append(f"Hinweis: {v['hinweis']}")
            teile.append(absaetze_zu_text(v.get("absaetze", [])))
    return "\n".join(teile)


async def speichern(
    kuerzel: str,
    text: str,
    kommentar: str,
    basis_version: int | None = None,
    neu: bool = False,
    titel: str | None = None,
    gruppe: str | None = None,
    herkunft_zusatz: str | None = None,
) -> str:
    try:
        absaetze = text_zu_absaetze(text)
    except ValueError as e:
        return f"Nicht gespeichert: {e}"
    if len(absaetze) > 400:
        return "Nicht gespeichert: höchstens 400 Absätze."
    kommentar = (kommentar or "").strip()
    if not kommentar:
        return "Nicht gespeichert: kommentar (was und warum geändert) fehlt."

    db = _db()

    if neu:
        id_ = kuerzel.strip()
        if not re.fullmatch(r"[A-Za-z0-9ÄÖÜäöü_-]{1,40}", id_):
            return "Nicht gespeichert: Kürzel nur Buchstaben, Ziffern, _ und -, höchstens 40 Zeichen (z.B. StGB146a)."
        if not titel or len(titel) > 300:
            return "Nicht gespeichert: titel fehlt oder ist länger als 300 Zeichen."
        if gruppe not in GRUPPEN:
            return f"Nicht gespeichert: gruppe muss eine von {', '.join(GRUPPEN)} sein."
        herkunft = [f"hinzugefügt am {datetime.now().strftime('%d.%m.%Y')} (chatresearcher)"]
        if herkunft_zusatz:
            herkunft.append(herkunft_zusatz.strip())
        m = re.search(r"(\d+[a-z]{0,20})$", id_)
        daten = {
            "kuerzel": id_, "titel": titel.strip(), "gruppe": gruppe, "absaetze": absaetze,
            "herkunft": herkunft, "marker_beginn": None, "marker_ende": None, "geloescht": False,
            "ordnung": None, "artikel": m.group(1) if m else None,
        }
    else:
        id_ = await _finde_id(kuerzel)
        if not id_:
            return f"Nicht gespeichert: kein Baustein «{kuerzel}». Für einen neuen Baustein neu=true setzen."
        if basis_version is None:
            return "Nicht gespeichert: basis_version (die mit textbaustein_lesen gelesene Version) fehlt."
        if gruppe is not None and gruppe not in GRUPPEN:
            return f"Nicht gespeichert: gruppe muss eine von {', '.join(GRUPPEN)} sein."
        daten = None  # wird in der Transaktion aus dem aktuellen Stand gebildet

    ref = db.collection("bausteine").document(id_)

    @firestore.async_transactional
    async def schreibe(tx):
        snap = await ref.get(transaction=tx)
        if neu:
            if snap.exists:
                raise _Konflikt(f"Das Kürzel «{id_}» gibt es bereits. Bestehenden Baustein lesen und ändern.")
            version, d = 1, dict(daten)
        else:
            if not snap.exists:
                raise _Konflikt("Den Baustein gibt es nicht mehr.")
            jetzt = snap.to_dict()
            if jetzt.get("version") != basis_version:
                raise _Konflikt(
                    f"{jetzt.get('geaendert_von')} hat den Baustein inzwischen geändert (jetzt Version "
                    f"{jetzt.get('version')}, gelesen {basis_version}). Neu lesen, Änderung neu vorlegen."
                )
            # nur die gespeicherten Felder der App übernehmen (wie rohdaten() in speichern.js)
            d = {k: jetzt.get(k) for k in ("kuerzel", "titel", "gruppe", "herkunft", "marker_beginn",
                                             "marker_ende", "geloescht", "ordnung", "artikel")}
            d["herkunft"] = list(d.get("herkunft") or [])
            d["geloescht"] = bool(d.get("geloescht"))
            d["absaetze"] = absaetze
            if titel:
                d["titel"] = titel.strip()[:300]
            if gruppe:
                d["gruppe"] = gruppe
            if herkunft_zusatz:
                d["herkunft"].append(herkunft_zusatz.strip())
            version = basis_version + 1
        d.update({"version": version, "geaendert": firestore.SERVER_TIMESTAMP, "geaendert_von": AUTOR})
        tx.set(ref, d)
        tx.set(ref.collection("versionen").document(f"v{version}"), {**d, "kommentar": kommentar[:500]})
        return version

    try:
        version = await schreibe(db.transaction())
    except _Konflikt as e:
        return f"Nicht gespeichert: {e}"
    art = "angelegt" if neu else "gespeichert"
    return (
        f"Textbaustein {id_} {art} als Version {version} (geändert von «{AUTOR}», Kommentar: {kommentar[:500]}). "
        f"Frühere Fassungen bleiben in der App unter «Versionen» wiederherstellbar. Link: {_link(id_)}"
    )


class _Konflikt(Exception):
    pass


# ---------------------------------------------------------------- Tool-Definitionen

_FORMAT = (
    "Textformat: Absätze durch Leerzeile getrennt; {wahl: der | die} = Auswahl, {feld: …} = Ausfüllfeld, "
    "{lücke} = Lücke; **fett**, *kursiv*, __unterstrichen__. Diese Platzhalter beim Ändern unverändert lassen. "
    "Keine #Beginn/#Ende-Marker in den Text schreiben (setzt die App beim Kopieren)."
)

TOOL_DEFINITIONS = [
    {
        "name": "textbausteine_suchen",
        "description": (
            "Durchsucht die aktuelle Sammlung «Textbausteine Strafrecht» des Kriminalgerichts "
            "(App krg-textbausteine, massgebliche Fassung – nicht die Kopie in den Skill-Ressourcen). "
            "Ohne Suchbegriff: Verzeichnis aller Bausteine (Kürzel, Titel, Gruppe, Version). "
            "Mit Suchbegriff: alle Wörter müssen in Kürzel, Titel oder Text vorkommen; darum wenige, "
            "kennzeichnende Wörter oder das Kürzel verwenden. Zu einem Artikel gibt es oft mehrere Bausteine "
            "(z.B. StGB158, StGB158a): alle Treffer prüfen, nicht nur den ersten."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "suchbegriff": {"type": "string", "description": "z.B. «Betrug», «StGB146», «Arglist». Leer = alle."},
                "gruppe": {"type": "string", "enum": GRUPPEN, "description": "Optional: Treffer dieser Gruppe zuerst (schränkt nicht ein)."},
            },
        },
    },
    {
        "name": "textbaustein_lesen",
        "description": (
            "Liest einen Textbaustein vollständig in der aktuellen Fassung, mit Version, Herkunft, Link und Varianten. "
            "Vor jeder Änderung aufrufen; die Version wird für textbaustein_speichern gebraucht. " + _FORMAT
        ),
        "input_schema": {
            "type": "object",
            "properties": {"kuerzel": {"type": "string", "description": "Kürzel, z.B. StGB146 oder SVG91a."}},
            "required": ["kuerzel"],
        },
    },
    {
        "name": "textbaustein_speichern",
        "description": (
            "Speichert einen Textbaustein in der Sammlung als neue Version (ändert die Hauptfassung, "
            "die alle am Gericht verwenden) oder legt einen neuen an (neu=true). "
            "NUR AUFRUFEN, wenn der Benutzer den vollständigen neuen Text im Chat gesehen und dem Speichern "
            "ausdrücklich zugestimmt hat (z.B. «ja, speichern»). Vorher immer: Baustein lesen, Änderung "
            "vorlegen (was ändert sich), Zustimmung abwarten. Nie aus eigenem Antrieb speichern. "
            "Übergeben wird der ganze Text, nicht nur die Änderung. " + _FORMAT
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "kuerzel": {"type": "string", "description": "Kürzel des Bausteins (bei neu: das neue Kürzel, z.B. StGB146a)."},
                "text": {"type": "string", "description": "Vollständiger Text des Bausteins im Textformat."},
                "basis_version": {"type": "integer", "description": "Version, die mit textbaustein_lesen gelesen wurde (bei Änderung Pflicht)."},
                "kommentar": {"type": "string", "description": "Kurz, was und warum geändert wurde (erscheint im Versionsverlauf)."},
                "zustimmung": {"type": "string", "description": "Die Antwort des Benutzers, mit der er dem Speichern zugestimmt hat, wörtlich."},
                "neu": {"type": "boolean", "description": "true = neuen Baustein anlegen."},
                "titel": {"type": "string", "description": "Titel (bei neu Pflicht, sonst nur zum Ändern)."},
                "gruppe": {"type": "string", "enum": GRUPPEN, "description": "Gruppe (bei neu Pflicht)."},
                "herkunft_zusatz": {"type": "string", "description": "Optionale Herkunftszeile, z.B. «aktualisiert am 17.12.2026 (BGE 150 IV 1)»."},
            },
            "required": ["kuerzel", "text", "kommentar", "zustimmung"],
        },
    },
]

TOOL_NAMES = {t["name"] for t in TOOL_DEFINITIONS}


async def ausfuehren(name: str, inp: dict) -> str:
    try:
        if name == "textbausteine_suchen":
            return await suchen(inp.get("suchbegriff", ""), inp.get("gruppe", ""))
        if name == "textbaustein_lesen":
            return await lesen(inp["kuerzel"])
        if name == "textbaustein_speichern":
            if not (inp.get("zustimmung") or "").strip():
                return "Nicht gespeichert: Zustimmung des Benutzers fehlt. Änderung vorlegen und fragen."
            return await speichern(
                kuerzel=inp["kuerzel"], text=inp["text"], kommentar=inp.get("kommentar", ""),
                basis_version=inp.get("basis_version"), neu=bool(inp.get("neu")),
                titel=inp.get("titel"), gruppe=inp.get("gruppe"), herkunft_zusatz=inp.get("herkunft_zusatz"),
            )
    except KeyError as e:
        return f"Parameter fehlt: {e}"
    except Exception as e:  # Firestore nicht erreichbar u.ä.
        return f"Textbausteine nicht erreichbar: {type(e).__name__}: {e}"
    return f"Unbekanntes Tool: {name}"
