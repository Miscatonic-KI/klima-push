#!/usr/bin/env python3
"""
Klima-Push, Etappe 1 (ohne KI)

Was das Skript tut:
1. Es lädt die Seite summary.html deines Klima-Dashboards.
2. Es liest pro Kategorie die Zeile "▲ 45 neue Meldungen (24h) | Vortag: 15".
3. Es prüft mit einer einfachen Regel, ob eine Kategorie auffällig ist.
4. Wenn ja, schickt es EINE Nachricht an dein ntfy-Thema.
5. Es merkt sich den Datenstand in state.json, damit es nicht doppelt meldet.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------------------
# EINSTELLUNGEN - nur diese Werte musst du ggf. später ändern
# ---------------------------------------------------------------------------

# Eine Kategorie gilt als auffällig, wenn BEIDES zutrifft:
#   1) mindestens so viele neue Meldungen in 24h ...
MIN_NEU = 10
#   2) ... und mindestens so viel mal mehr als am Vortag
#      (1.5 = anderthalb mal so viele, 2 = doppelt so viele).
#      Höherer Wert = weniger Meldungen auf dein Handy.
FAKTOR = 1.5

# Anzahl Schlagzeilen pro auffälliger Kategorie in der Nachricht
SCHLAGZEILEN = 2

# Höchstens so viele Kategorien kommen in EINE Nachricht (die mit dem
# größten Anstieg zuerst). Der Rest wird als "... und N weitere" erwähnt.
MAX_KATEGORIEN = 6

# Nachts (22 bis 7 Uhr deutsche Zeit) kommt die Nachricht leise,
# also ohne Ton. Tagsüber normal.
RUHE_VON = 22
RUHE_BIS = 7

# ---------------------------------------------------------------------------
# AB HIER NICHTS MEHR ÄNDERN
# ---------------------------------------------------------------------------

SEITE = "https://miscatonic-ki.github.io/Klima-Dashboard/summary.html"
NTFY_SERVER = "https://ntfy.sh"
STATE_DATEI = "state.json"
VERLAUF_MAX = 60  # ca. 10 Tage bei 6 Läufen pro Tag

KOPF = re.compile(
    r"^(\d+\.\d+)\s+(.*?)\s*[▲▼▶►⏵]?\s*(\d+)\s+neue Meldungen?\s*\(24h\)"
    r"\s*\|\s*Vortag:\s*(\d+)",
    re.IGNORECASE,
)
STAND = re.compile(
    r"Datenstand:\s*(\d{1,2}\.\d{1,2}\.\d{4})\s*,?\s*(\d{1,2}:\d{2})"
)


def sauber(text):
    return re.sub(r"\s+", " ", text).strip()


class SeitenLeser(HTMLParser):
    """Sammelt Überschriften und Links der Seite."""

    def __init__(self):
        super().__init__()
        self.in_h = False
        self.in_a = False
        self.buf_h = []
        self.buf_a = []
        self.alles = []
        self.items = []  # ("h", Text) oder ("a", Text)

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "h2", "h3", "h4"):
            self.in_h = True
            self.buf_h = []
        elif tag == "a":
            self.in_a = True
            self.buf_a = []

    def handle_endtag(self, tag):
        if tag in ("h1", "h2", "h3", "h4") and self.in_h:
            self.items.append(("h", sauber("".join(self.buf_h))))
            self.in_h = False
        elif tag == "a" and self.in_a:
            self.items.append(("a", sauber("".join(self.buf_a))))
            self.in_a = False

    def handle_data(self, data):
        self.alles.append(data)
        if self.in_h:
            self.buf_h.append(data)
        if self.in_a:
            self.buf_a.append(data)


def seite_holen():
    anfrage = urllib.request.Request(
        SEITE, headers={"User-Agent": "klima-push/1.0"}
    )
    with urllib.request.urlopen(anfrage, timeout=30) as antwort:
        return antwort.read().decode("utf-8", errors="replace")


def auswerten(html):
    """Gibt (Datenstand, Liste der Kategorien) zurück."""
    leser = SeitenLeser()
    leser.feed(html)

    treffer = STAND.search(sauber(" ".join(leser.alles)))
    stand = f"{treffer.group(1)} {treffer.group(2)}" if treffer else None

    kategorien = []
    aktuell = None
    for art, text in leser.items:
        if art == "h":
            m = KOPF.match(text)
            if m:
                titel = re.sub(r"\s*\(DE/EN\)", "", m.group(2)).strip()
                aktuell = {
                    "id": m.group(1),
                    "titel": titel,
                    "neu": int(m.group(3)),
                    "vortag": int(m.group(4)),
                    "schlagzeilen": [],
                }
                kategorien.append(aktuell)
            else:
                aktuell = None  # andere Überschrift: Abschnitt endet
        elif art == "a" and aktuell and text:
            aktuell["schlagzeilen"].append(text)
    return stand, kategorien


def auffaellig(k):
    # Vortag = 0 gilt als "unklar" (kommt z. B. nach einem Neustart des
    # Dashboards vor) und löst keine Meldung aus.
    if k["vortag"] == 0:
        return False
    return k["neu"] >= MIN_NEU and k["neu"] >= FAKTOR * k["vortag"]


def anstieg(k):
    return k["neu"] / max(k["vortag"], 1)


def kuerzen(text, n=95):
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def nachricht_bauen(stand, treffer, kategorien, manuell):
    if treffer:
        sortiert = sorted(treffer, key=lambda x: -anstieg(x))
        zeigen = sortiert[:MAX_KATEGORIEN]
        rest = len(sortiert) - len(zeigen)
        titel = f"Klima-Radar: {len(treffer)} auffällig"
        zeilen = [f"Stand {stand}" if stand else "Neuer Stand"]
        for k in zeigen:
            zeilen.append("")
            zeilen.append(
                f"▲ {k['id']} {k['titel']}: {k['neu']} neu "
                f"(Vortag {k['vortag']})"
            )
            for s in k["schlagzeilen"][:SCHLAGZEILEN]:
                zeilen.append(f"• {kuerzen(s)}")
        if rest > 0:
            zeilen.append("")
            zeilen.append(f"… und {rest} weitere Kategorien (Details im Dashboard)")
        text = "\n".join(zeilen)
        # Sicherheitsnetz: ntfy erlaubt ca. 4096 Bytes
        while len(text.encode("utf-8")) > 3500 and "\n" in text:
            text = text.rsplit("\n", 1)[0]
        return titel, text

    # nur bei manuellem Testlauf: alles-ruhig-Nachricht
    zeilen = [f"Stand {stand}" if stand else "Stand unbekannt", ""]
    for k in kategorien:
        zeilen.append(f"{k['id']} {k['titel']}: {k['neu']} (Vortag {k['vortag']})")
    text = "\n".join(zeilen)
    while len(text.encode("utf-8")) > 3500 and "\n" in text:
        text = text.rsplit("\n", 1)[0]
    return "Testlauf: nichts auffällig", text


def senden(topic, titel, text, prio):
    daten = json.dumps(
        {
            "topic": topic,
            "title": titel,
            "message": text,
            "priority": prio,
            "tags": ["earth_africa"],
            "click": SEITE,
        }
    ).encode("utf-8")
    anfrage = urllib.request.Request(
        NTFY_SERVER,
        data=daten,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "klima-push/1.0",
        },
        method="POST",
    )
    for versuch in (1, 2):
        try:
            with urllib.request.urlopen(anfrage, timeout=30) as antwort:
                antwort.read()
            return
        except urllib.error.HTTPError as fehler:
            antwort_text = fehler.read().decode("utf-8", errors="replace")[:300]
            print(f"ntfy-Fehler {fehler.code}: {antwort_text}")
            if fehler.code >= 500 and versuch == 1:
                time.sleep(5)  # kurzer zweiter Versuch bei Serverproblemen
                continue
            raise


def prioritaet():
    stunde = datetime.now(ZoneInfo("Europe/Berlin")).hour
    nachts = stunde >= RUHE_VON or stunde < RUHE_BIS
    return 2 if nachts else 3  # 2 = leise, 3 = normal


def state_laden():
    if os.path.exists(STATE_DATEI):
        with open(STATE_DATEI, encoding="utf-8") as f:
            return json.load(f)
    return {"letzter_stand": None, "verlauf": []}


def state_speichern(state):
    with open(STATE_DATEI, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def main():
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        sys.exit("FEHLER: Das Secret NTFY_TOPIC fehlt oder ist leer.")
    manuell = bool(os.environ.get("MANUELL"))

    state = state_laden()
    if not os.path.exists(STATE_DATEI):
        state_speichern(state)

    html = seite_holen()
    stand, kategorien = auswerten(html)

    if not kategorien:
        senden(
            topic,
            "Klima-Push: Seite nicht lesbar",
            "Das Skript findet keine Kategorien mehr. "
            "Hat sich die Seite summary.html verändert?",
            4,
        )
        sys.exit("FEHLER: keine Kategorien gefunden.")

    # Übersicht ins Protokoll (sichtbar unter Actions)
    print(f"Datenstand: {stand}")
    for k in kategorien:
        marke = "  <-- auffällig" if auffaellig(k) else ""
        print(f"{k['id']:>4}  {k['neu']:>3} neu / Vortag {k['vortag']:>3}  "
              f"{k['titel']}{marke}")

    kennung = stand or json.dumps([[k["id"], k["neu"], k["vortag"]] for k in kategorien])

    if not manuell and state.get("letzter_stand") == kennung:
        print("Noch derselbe Datenstand wie beim letzten Lauf. Nichts zu tun.")
        return

    treffer = [k for k in kategorien if auffaellig(k)]

    if treffer or manuell:
        titel, text = nachricht_bauen(stand, treffer, kategorien, manuell)
        senden(topic, titel, text, prioritaet())
        print("Nachricht gesendet.")
    else:
        print("Nichts auffällig, keine Nachricht.")

    if not manuell:
        state["letzter_stand"] = kennung
        state["verlauf"].append(
            {"stand": kennung,
             "werte": {k["id"]: [k["neu"], k["vortag"]] for k in kategorien}}
        )
        state["verlauf"] = state["verlauf"][-VERLAUF_MAX:]
        state_speichern(state)


if __name__ == "__main__":
    main()
