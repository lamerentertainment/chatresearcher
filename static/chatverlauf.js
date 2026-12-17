// Frühere Chats: nur im Browser dieses Geräts gespeichert (IndexedDB, Rückfall localStorage).
// Muster wie die Dokumentenverwaltung in iusable_anonymization (src/utils/documentCache.js).
//
// Unabhängig davon protokolliert der Server jede Anfrage in Firestore; dieser Speicher dient
// nur der Person selbst, um frühere Chats wieder zu öffnen und weiterzuführen.
// Achtung: Im SharePoint-iframe trennt der Browser den Speicher nach Hauptseite
// (luch0.sharepoint.com, .mcas.ms und Direktaufruf haben je eigene Verläufe).
//
// Eintrag: { id, name, createdAt, updatedAt, history: [{role, content}], ansicht: HTML|null, anzahl }
(function () {
  const DB_NAME = "chatresearcher";
  const STORE = "chats";
  const LS_KEY = "chatresearcher.chats.fallback";
  const MAX_CHATS = 500;
  const EXPORT_ART = "chatresearcher-chats";

  let dbPromise = null;

  function openDb() {
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve, reject) => {
      try {
        const req = indexedDB.open(DB_NAME, 1);
        req.onupgradeneeded = () => {
          const db = req.result;
          if (!db.objectStoreNames.contains(STORE)) {
            const os = db.createObjectStore(STORE, { keyPath: "id" });
            os.createIndex("updatedAt", "updatedAt");
          }
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
      } catch (e) {
        reject(e);
      }
    });
    dbPromise.catch(() => { dbPromise = null; });
    return dbPromise;
  }

  function lsReadAll() {
    try { return JSON.parse(localStorage.getItem(LS_KEY) || "[]"); } catch { return []; }
  }
  function lsWriteAll(arr) {
    localStorage.setItem(LS_KEY, JSON.stringify(arr)); // wirft bei vollem Speicher
  }

  async function tx(mode, fn) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
      const t = db.transaction(STORE, mode);
      let ergebnis;
      const req = fn(t.objectStore(STORE));
      if (req) req.onsuccess = () => { ergebnis = req.result; };
      t.oncomplete = () => resolve(ergebnis);
      t.onerror = () => reject(t.error);
      t.onabort = () => reject(t.error);
    });
  }

  const neueste = (a, b) => (b.updatedAt || 0) - (a.updatedAt || 0);
  const uuid = () => (crypto && crypto.randomUUID ? crypto.randomUUID() : "id-" + Date.now().toString(36) + Math.random().toString(36).slice(2));

  async function alle() {
    try {
      return ((await tx("readonly", s => s.getAll())) || []).sort(neueste);
    } catch {
      return lsReadAll().sort(neueste);
    }
  }

  // Ältere Chats über der Obergrenze entfernen
  async function kuerzen() {
    const liste = await alle();
    const weg = liste.slice(MAX_CHATS);
    for (const c of weg) await entfernen(c.id);
  }

  async function speichern(rec) {
    try {
      await tx("readwrite", s => s.put(rec));
    } catch {
      const liste = lsReadAll().filter(c => c.id !== rec.id);
      liste.push(rec);
      liste.sort(neueste);
      try {
        lsWriteAll(liste.slice(0, MAX_CHATS));
      } catch {
        // localStorage voll: ohne Ansicht nochmals versuchen (Text bleibt erhalten)
        lsWriteAll(liste.slice(0, MAX_CHATS).map(c => ({ ...c, ansicht: null })));
      }
    }
    await kuerzen();
    return rec;
  }

  async function entfernen(id) {
    try {
      await tx("readwrite", s => s.delete(id));
    } catch {
      try { lsWriteAll(lsReadAll().filter(c => c.id !== id)); } catch {}
    }
  }

  function textVon(rec) {
    return (rec.history || []).map(m => (typeof m.content === "string" ? m.content : "")).join("\n");
  }

  window.ChatVerlauf = {
    MAX_CHATS,

    // Liste, neueste zuerst; Suche in Titel und Inhalt (Fragen und Antworten)
    async liste({ suche = "" } = {}) {
      const q = suche.trim().toLowerCase();
      const liste = await alle();
      if (!q) return liste.map(c => ({ ...c, treffer: 0 }));
      return liste
        .map(c => {
          const inTitel = (c.name || "").toLowerCase().includes(q);
          const text = textVon(c).toLowerCase();
          let treffer = 0, i = text.indexOf(q);
          while (i !== -1 && treffer < 999) { treffer++; i = text.indexOf(q, i + q.length); }
          return inTitel || treffer ? { ...c, treffer } : null;
        })
        .filter(Boolean);
    },

    async holen(id) {
      try {
        return (await tx("readonly", s => s.get(id))) || null;
      } catch {
        return lsReadAll().find(c => c.id === id) || null;
      }
    },

    // Neu anlegen (ohne id) oder aktualisieren (mit id). name bleibt, wenn schon gesetzt.
    async sichern({ id, name, history, ansicht }) {
      const jetzt = Date.now();
      const alt = id ? await this.holen(id) : null;
      const rec = {
        id: alt ? alt.id : uuid(),
        name: (alt && alt.name) || (name || "").trim() || "Chat",
        createdAt: alt ? alt.createdAt : jetzt,
        updatedAt: jetzt,
        history: history || [],
        ansicht: ansicht || null,
        anzahl: (history || []).filter(m => m.role === "user").length,
      };
      return speichern(rec);
    },

    async umbenennen(id, name) {
      const rec = await this.holen(id);
      if (!rec || !name.trim()) return null;
      rec.name = name.trim();
      return speichern(rec); // updatedAt bleibt: Umbenennen verschiebt nicht nach oben
    },

    entfernen,

    async alleEntfernen() {
      try {
        await tx("readwrite", s => s.clear());
      } catch {}
      try { localStorage.removeItem(LS_KEY); } catch {}
    },

    async exportieren() {
      return { art: EXPORT_ART, version: 1, exportiert: new Date().toISOString(), chats: await alle() };
    },

    // Import aus einer Exportdatei. Die gespeicherte Ansicht (HTML) wird bewusst verworfen und
    // beim Öffnen aus dem Text neu aufgebaut, damit eine fremde Datei kein HTML einschleusen kann.
    async importieren(daten) {
      const liste = Array.isArray(daten) ? daten : daten && daten.art === EXPORT_ART ? daten.chats : null;
      if (!Array.isArray(liste)) throw new Error("Keine Exportdatei des Chat Researchers.");
      let n = 0;
      for (const c of liste) {
        if (!c || !Array.isArray(c.history)) continue;
        const history = c.history
          .filter(m => m && (m.role === "user" || m.role === "assistant") && typeof m.content === "string")
          .map(m => ({ role: m.role, content: m.content }));
        if (!history.some(m => m.role === "user")) continue;
        await speichern({
          id: typeof c.id === "string" && c.id ? c.id : uuid(),
          name: String(c.name || "Chat").slice(0, 200),
          createdAt: Number(c.createdAt) || Date.now(),
          updatedAt: Number(c.updatedAt) || Date.now(),
          history,
          ansicht: null,
          anzahl: history.filter(m => m.role === "user").length,
        });
        n++;
      }
      return n;
    },
  };
})();
