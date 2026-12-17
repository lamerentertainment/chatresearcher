"""Kopiert die Chatresearcher-Daten (requests, settings, skills) eines Mandanten
von einer Firestore-Datenbank in eine andere. Dokument-IDs und Zeitstempel bleiben erhalten;
bereits vorhandene Dokumente werden überschrieben (wiederholbar).

Aufruf:
  python scripts/migrate_firestore.py --von gen-lang-client-0915148106/(default) \
      --nach batch-anon/chatresearcher --tenant krg [--probelauf]
"""
import argparse
from google.cloud import firestore

SAMMLUNGEN = ["requests", "settings", "skills"]


def client(ziel):
    projekt, datenbank = ziel.split("/", 1)
    return firestore.Client(project=projekt, database=datenbank)


def gehoert_zu(sammlung, doc, tenant):
    daten = doc.to_dict() or {}
    if sammlung == "settings":
        return doc.id == tenant
    return daten.get("tenant", tenant) == tenant


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--von", required=True)
    ap.add_argument("--nach", required=True)
    ap.add_argument("--tenant", required=True)
    ap.add_argument("--probelauf", action="store_true")
    a = ap.parse_args()
    quelle, ziel = client(a.von), client(a.nach)
    for sammlung in SAMMLUNGEN:
        docs = [d for d in quelle.collection(sammlung).stream() if gehoert_zu(sammlung, d, a.tenant)]
        print(f"{sammlung}: {len(docs)} Dokumente für {a.tenant}")
        if a.probelauf:
            continue
        batch, n = ziel.batch(), 0
        for d in docs:
            batch.set(ziel.collection(sammlung).document(d.id), d.to_dict())
            n += 1
            if n % 400 == 0:
                batch.commit(); batch = ziel.batch()
        batch.commit()
        kopiert = sum(1 for _ in ziel.collection(sammlung).stream())
        print(f"  → im Ziel jetzt {kopiert}")


if __name__ == "__main__":
    main()
