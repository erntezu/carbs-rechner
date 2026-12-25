"""Rechenlogik des Carbs-Rechners (ohne Streamlit).

Verhältnisse sind immer Glukosequellen : Fruktose = 1 : r, bezogen auf die
enthaltenen Kohlenhydrate (nicht auf das Pulvergewicht). 2:1 entspricht 1:0.5.

Zeiten im Plan sind Minuten ab Fahrtbeginn, intern wird in Stunden gerechnet.
Flaschen werden gleichmäßig über ihren Zeitraum getrunken.
Riegel/Gele werden zu einem Zeitpunkt (start_min) gegessen; ihre KH kommen
verzögert ins Blut. Wie lange, hängt nur von Menge und Verhältnis ab (nicht vom
Typ), siehe wirkzeit(). Die Werte sind ein Schätzmodell, keine Messung.
"""

import copy
import uuid

import numpy as np

PLAN_FORMAT_VERSION = 1
TOLERANZ_G = 1e-6          # Rechen-Toleranz für Grammwerte
TOLERANZ_RATE = 10.0       # ab dieser Abweichung (g/h) wird ein Abschnitt markiert
ABSCHNITT_MAX_H = 0.5      # feinste Auflösung der Bilanz (Stunden)
# Aufnahmemodell (Schätzwerte)
MAX_GLUKOSE_G_H = 60.0     # Transportgrenze Glukose/Maltodextrin im Darm
MAX_FRUKTOSE_G_H = 48.0    # Transportgrenze Fruktose (eigener Transporter)
ANLAUF_MIN = 10            # Essen bis erste KH im Blut
NACHLAUF_MIN = 15          # Blut bis im Muskel verbraucht
TOLERANZ_FRUKTOSE = 0.05   # ab diesem Fehlbetrag (g) wird Fruktose markiert


# ---------------------------------------------------------------------------
# Bestehende Grundfunktionen (aus app.py übernommen)
# ---------------------------------------------------------------------------

def mischung_aufteilen(gesamt, verhaeltnis):
    """Teilt eine KH-Menge nach 1:r in Glukosequellen und Fruktose."""
    malto_gesamt = gesamt / (1 + verhaeltnis)
    fructose = gesamt - malto_gesamt
    return malto_gesamt, fructose


def gesamt_berechnen(carbs_pro_stunde, dauer):
    return carbs_pro_stunde * dauer


def verhaeltnis_berechnen(carbs_pro_stunde):
    """Bestehende automatische Verhältnisregel (Software-Heuristik)."""
    if carbs_pro_stunde <= 60:
        return 0.0
    elif carbs_pro_stunde <= 90:
        return (carbs_pro_stunde - 60) / 30 * 0.5
    elif carbs_pro_stunde < 120:
        return 0.5 + (carbs_pro_stunde - 90) / 30 * 0.3
    else:
        return 0.8


def konzentration_berechnen(carbs_pro_flasche, volumen_pro_flasche):
    return carbs_pro_flasche / volumen_pro_flasche * 100


def fruktose_anteil(verhaeltnis):
    """Fruktoseanteil an den KH bei 1:r."""
    return verhaeltnis / (1 + verhaeltnis)


def mindest_fruktose(kh_ziel, verhaeltnis):
    """Mindestfruktose = T * r / (1 + r)."""
    return kh_ziel * fruktose_anteil(verhaeltnis)


def pulver_menge(kh, kh_pro_100g):
    """Pulvermenge = benötigte KH / (KH pro 100 g / 100)."""
    if not (0 < kh_pro_100g <= 100):
        raise ValueError("KH-Gehalt muss > 0 und <= 100 g pro 100 g sein.")
    return kh / (kh_pro_100g / 100)


def verhaeltnis_text(r):
    """'1 : 0.5 (2 : 1)' – einheitliche Beschriftung Glukosequellen : Fruktose."""
    if r is None:
        return "nicht definiert"
    text = f"1 : {r:.2f}".rstrip("0").rstrip(".").rstrip(",")
    if r > 0:
        umgekehrt = 1 / r
        text += f" (entspricht {umgekehrt:.2f}".rstrip("0").rstrip(".") + " : 1)"
    else:
        text += " (nur Glukosequellen)"
    return text


# ---------------------------------------------------------------------------
# Datenmodell
# ---------------------------------------------------------------------------

def neue_id():
    return uuid.uuid4().hex[:12]


def neue_flasche(name="Flasche", start_min=0, ende_min=60):
    return {
        "id": neue_id(),
        "art": "flasche",
        "name": name,
        "start_min": int(start_min),
        "ende_min": int(ende_min),
        "volumen_ml": 500.0,
        "pulver_modus": "selbst",
        "malto_kh_prozent": 96.0,
        "fructose_kh_prozent": 100.0,
        "fertig_verhaeltnis": 0.8,
        "fertig_kh_prozent": 90.0,
    }


def neuer_zusatz(name="Riegel", typ="Riegel", start_min=0):
    return {
        "id": neue_id(),
        "art": "zusatz",
        "typ": typ,
        "name": name,
        "start_min": int(start_min),
        "anzahl": 1.0,
        "kh_pro_stueck": 40.0,
        "verhaeltnis": 0.5,
    }


def standard_plan():
    """Startplan wie bisherige Standardwerte: 2 h, 90 g/h, 2 Flaschen."""
    return {
        "dauer_h": 2.0,
        "carbs_pro_stunde": 90,
        "verhaeltnis_modus": "automatisch",
        "eigenes_verhaeltnis": 0.5,
        "eintraege": [
            neue_flasche("Flasche 1", 0, 60),
            neue_flasche("Flasche 2", 60, 120),
        ],
    }


ZUSATZ_TYPEN = ["Riegel", "Gel", "Sonstiges"]


def _zahl(wert, standard, typ=float):
    try:
        return typ(wert)
    except (TypeError, ValueError):
        return standard


def plan_normalisieren(daten):
    """Füllt fehlende Felder mit Standardwerten und erzwingt Typen.

    Unbekannte oder kaputte Einträge werden übersprungen statt die App
    abstürzen zu lassen. Gibt einen neuen Plan zurück.
    """
    basis = standard_plan()
    if not isinstance(daten, dict):
        return basis
    plan = {
        "dauer_h": _zahl(daten.get("dauer_h"), basis["dauer_h"]),
        "carbs_pro_stunde": _zahl(daten.get("carbs_pro_stunde"), basis["carbs_pro_stunde"], int),
        "verhaeltnis_modus": daten.get("verhaeltnis_modus")
        if daten.get("verhaeltnis_modus") in ("automatisch", "eigen") else "automatisch",
        "eigenes_verhaeltnis": _zahl(daten.get("eigenes_verhaeltnis"), basis["eigenes_verhaeltnis"]),
        "eintraege": [],
    }
    gesehene_ids = set()
    for roh in daten.get("eintraege", []) or []:
        if not isinstance(roh, dict) or roh.get("art") not in ("flasche", "zusatz"):
            continue
        vorlage = neue_flasche() if roh["art"] == "flasche" else neuer_zusatz()
        eintrag = {}
        for feld, std in vorlage.items():
            wert = roh.get(feld, std)
            if isinstance(std, bool) or feld in ("id", "art", "name", "typ", "pulver_modus"):
                eintrag[feld] = str(wert) if wert is not None else std
            elif isinstance(std, int):
                eintrag[feld] = _zahl(wert, std, int)
            else:
                eintrag[feld] = _zahl(wert, std, float)
        if eintrag["id"] in gesehene_ids or not eintrag["id"]:
            eintrag["id"] = neue_id()
        gesehene_ids.add(eintrag["id"])
        if eintrag["art"] == "flasche" and eintrag["pulver_modus"] not in ("selbst", "fertig"):
            eintrag["pulver_modus"] = "selbst"
        if eintrag["art"] == "zusatz" and eintrag["typ"] not in ZUSATZ_TYPEN:
            eintrag["typ"] = "Sonstiges"
        if eintrag["art"] == "zusatz" and "ende_min" in roh:
            plan["eintraege"].extend(_alten_zeitraum_aufteilen(eintrag, _zahl(roh["ende_min"], 0, int)))
        else:
            plan["eintraege"].append(eintrag)
    return plan


def _alten_zeitraum_aufteilen(eintrag, ende_min):
    """Alte Pläne: mehrere Riegel über einen Zeitraum -> einzelne Zeitpunkte."""
    n = eintrag["anzahl"]
    if not (2 <= n <= 20 and n == int(n) and ende_min > eintrag["start_min"]):
        return [eintrag]
    schritt = (ende_min - eintrag["start_min"]) / n
    return [{**eintrag, "id": eintrag["id"] if i == 0 else neue_id(), "anzahl": 1.0,
             "start_min": int(round(eintrag["start_min"] + i * schritt))} for i in range(int(n))]


def eintrag_duplizieren(eintrag):
    kopie = copy.deepcopy(eintrag)
    kopie["id"] = neue_id()
    kopie["name"] = f"{eintrag['name']} (Kopie)"
    return kopie


def fahrt_minuten(plan):
    return int(round(plan["dauer_h"] * 60))


def aufnahme_anteil(t_min, ab, bis):
    """Anteil der KH, der t_min Minuten nach dem Essen angekommen ist (0..1)."""
    if t_min <= ab:
        return 0.0
    if t_min >= bis:
        return 1.0
    gipfel = ab + (bis - ab) / 3
    if t_min <= gipfel:
        return (t_min - ab) ** 2 / ((bis - ab) * (gipfel - ab))
    return 1.0 - (bis - t_min) ** 2 / ((bis - ab) * (bis - gipfel))


def zusatz_kh_gesamt(zusatz):
    """Gesamte KH eines Riegels/Gels = Stückzahl x KH pro Stück."""
    return zusatz["anzahl"] * zusatz["kh_pro_stueck"]


def wirkzeit(zusatz):
    """(erste KH im Blut, alles im Blut) in Minuten nach dem Essen.

    Glukose und Fruktose laufen parallel über getrennte Transporter; der
    langsamere bestimmt die Dauer bei voller Rate. Die Dreieckskurve braucht
    doppelt so lange, damit ihre Spitze genau an der Transportgrenze liegt.
    """
    menge = zusatz_kh_gesamt(zusatz)
    fruktose = menge * fruktose_anteil(zusatz["verhaeltnis"])
    minuten = 60 * max((menge - fruktose) / MAX_GLUKOSE_G_H, fruktose / MAX_FRUKTOSE_G_H)
    return ANLAUF_MIN, ANLAUF_MIN + 2 * minuten


def ziel_verhaeltnis(plan):
    if plan["verhaeltnis_modus"] == "eigen":
        return plan["eigenes_verhaeltnis"]
    return verhaeltnis_berechnen(plan["carbs_pro_stunde"])


# ---------------------------------------------------------------------------
# Prüfung
# ---------------------------------------------------------------------------

def plan_pruefen(plan):
    """Liefert Liste von (eintrag_id oder None, Fehlertext). Leer = gültig."""
    fehler = []
    if plan["dauer_h"] <= 0 or fahrt_minuten(plan) < 1:
        fehler.append((None, "Die Fahrtdauer muss größer als 0 sein."))
    if plan["carbs_pro_stunde"] <= 0:
        fehler.append((None, "Das KH-Ziel muss größer als 0 g/h sein."))
    if plan["eigenes_verhaeltnis"] < 0:
        fehler.append((None, "Das eigene Verhältnis darf nicht negativ sein."))
    dauer = fahrt_minuten(plan)
    for e in plan["eintraege"]:
        name = e["name"] or "(ohne Namen)"
        if e["art"] == "zusatz":
            if not (0 <= e["start_min"] <= dauer):
                fehler.append((e["id"], f"{name}: Zeitpunkt {e['start_min']} min liegt "
                                        f"nicht innerhalb der Fahrt (0–{dauer} min)."))
        elif e["start_min"] < 0 or e["ende_min"] > dauer:
            fehler.append((e["id"], f"{name}: Zeitraum {e['start_min']}–{e['ende_min']} min liegt "
                                    f"nicht innerhalb der Fahrt (0–{dauer} min)."))
        if e["art"] == "flasche" and e["start_min"] >= e["ende_min"]:
            fehler.append((e["id"], f"{name}: Start muss vor dem Ende liegen."))
        if e["art"] == "flasche":
            if e["volumen_ml"] <= 0:
                fehler.append((e["id"], f"{name}: Wasservolumen muss größer als 0 ml sein."))
            if e["pulver_modus"] == "selbst":
                for feld, label in (("malto_kh_prozent", "Maltodextrin"), ("fructose_kh_prozent", "Fruktose")):
                    if not (0 < e[feld] <= 100):
                        fehler.append((e["id"], f"{name}: KH-Gehalt {label}-Pulver muss > 0 und ≤ 100 g/100 g sein."))
            else:
                if not (0 < e["fertig_kh_prozent"] <= 100):
                    fehler.append((e["id"], f"{name}: KH-Gehalt des Fertigpulvers muss > 0 und ≤ 100 g/100 g sein."))
                if e["fertig_verhaeltnis"] < 0:
                    fehler.append((e["id"], f"{name}: Verhältnis des Fertigpulvers darf nicht negativ sein."))
        else:
            if e["anzahl"] < 0 or e["kh_pro_stueck"] < 0:
                fehler.append((e["id"], f"{name}: Stückzahl und KH pro Stück dürfen nicht negativ sein."))
            if e["verhaeltnis"] < 0:
                fehler.append((e["id"], f"{name}: Verhältnis darf nicht negativ sein."))
    return fehler


# ---------------------------------------------------------------------------
# Kleiner QP-Löser (primales Active-Set-Verfahren, nur numpy)
# ---------------------------------------------------------------------------

def _qp_loesen(H, g, A_eq, G, h, z0, max_iter=2000):
    """min 1/2 z'Hz + g'z  u. d. N.  A_eq z = A_eq z0,  G z >= h.

    H muss positiv definit sein, z0 zulässig. Liefert (z, konvergiert).
    """
    z = np.array(z0, dtype=float)
    n = z.size
    if A_eq is not None and len(A_eq):
        _, s, vt = np.linalg.svd(np.atleast_2d(A_eq), full_matrices=False)
        rang = int(np.sum(s > 1e-10 * max(s[0], 1.0)))
        A_eq = vt[:rang]
    else:
        A_eq = np.zeros((0, n))
    G = np.atleast_2d(G) if G is not None and len(G) else np.zeros((0, n))
    h = np.asarray(h, dtype=float) if len(G) else np.zeros(0)
    arbeit = []
    teilproblem_geloest = False  # nach vollem Schritt ist z Optimum auf der Arbeitsmenge
    for _ in range(max_iter):
        grad = H @ z + g
        C = np.vstack([A_eq, G[arbeit]]) if arbeit else A_eq
        m = C.shape[0]
        K = np.zeros((n + m, n + m))
        K[:n, :n] = H
        K[:n, n:] = -C.T
        K[n:, :n] = C
        rhs = np.concatenate([-grad, np.zeros(m)])
        try:
            loesung = np.linalg.solve(K, rhs)
        except np.linalg.LinAlgError:
            loesung = np.linalg.lstsq(K, rhs, rcond=None)[0]
        p, lam = loesung[:n], loesung[n:]
        if teilproblem_geloest or np.linalg.norm(p) <= 1e-10 * (1 + np.linalg.norm(z)):
            teilproblem_geloest = False
            lam_ungl = lam[A_eq.shape[0]:]
            if lam_ungl.size == 0 or lam_ungl.min() >= -1e-9 * (1 + np.abs(grad).max()):
                return z, True
            arbeit.pop(int(np.argmin(lam_ungl)))
            continue
        alpha, blockiert = 1.0, None
        Gp = G @ p
        for i in np.where(Gp < -1e-14)[0]:
            if i in arbeit:
                continue
            schritt = max(0.0, (h[i] - G[i] @ z) / Gp[i])
            if schritt < alpha:
                alpha, blockiert = schritt, int(i)
        z = z + alpha * p
        if blockiert is not None:
            arbeit.append(blockiert)
        else:
            teilproblem_geloest = True
    return z, False


# ---------------------------------------------------------------------------
# Automatisches Aufteilen
# ---------------------------------------------------------------------------

MAX_STUECK = 30
MAX_FLASCHEN = 12
VERTEIL_GEWICHT = 1.0    # wie stark Wunschzeitpunkte gegenüber glatten g/h zählen
ERSTES_ESSEN_MIN = 60    # erstes Riegel/Gel normalerweise nach dieser Zeit
FRUEHESTENS_MIN = 20     # auch bei vielen Stücken nicht früher
ENGER_ABSTAND_MIN = 25   # wird es enger, wird früher angefangen
FENSTER_ANTEIL_FEST = 0.4  # bei selbst eingestellten Flaschen mehr Spielraum, z. B. für Lücken
INNEN_GEWICHT = 0.1      # g/h-Abweichung innerhalb der Toleranz
AUSSEN_GEWICHT = 10.0     # Abweichung über die Toleranz hinaus
MIN_ABSTAND_ANTEIL = 0.7  # Mindestabstand als Anteil des gleichmäßigen Abstands (Dauer / Stückzahl)
FLASCHEN_GEWICHT = 0.4    # wie stark ähnlich volle Flaschen zählen


def plan_aufteilen(plan, vorrat, anzahl_flaschen, volumen_ml, flaschen_aufteilen=True):
    """Verteilt Flaschen und Riegel/Gele so, dass das g/h-Ziel möglichst gleichmäßig erreicht wird.

    Riegel/Gele (Sorten abwechselnd): das erste nach etwa einer Stunde, das letzte so
    spät, dass es noch ankommt, dazwischen gleiche Abstände. Das geht vor dem g/h-Ziel.
    Bei selbst eingestellten Flaschen dürfen die Zeiten davon etwas abweichen.

    vorrat: Liste aus {typ, anzahl, kh_pro_stueck, verhaeltnis}. Die Flaschen
    teilen die Fahrt in gleich lange Zeiträume. Mit flaschen_aufteilen=False
    bleiben die Flaschen aus dem Plan unverändert (anzahl_flaschen und volumen_ml
    zählen dann nicht). Die Essenszeitpunkte werden im
    5-Minuten-Raster gesucht (Suche mit mehreren Startpunkten, gute aber nicht
    garantiert beste Lösung). Alles soll bis Fahrtende im Blut sein.
    Gibt einen neuen Plan zurück, bei ungültigen Eingaben ValueError.
    """
    dauer = fahrt_minuten(plan) if plan["dauer_h"] > 0 else 0
    ziel = plan["carbs_pro_stunde"]
    if dauer < 5 or ziel <= 0:
        raise ValueError("Bitte zuerst Dauer und KH-Ziel oben eintragen.")
    if flaschen_aufteilen:
        n = int(anzahl_flaschen)
        if not (0 <= n <= min(MAX_FLASCHEN, dauer // 5)):
            raise ValueError(f"Anzahl Flaschen muss zwischen 0 und {min(MAX_FLASCHEN, dauer // 5)} liegen.")
        if n and not volumen_ml > 0:
            raise ValueError("Wasser je Flasche muss größer als 0 ml sein.")
    else:
        flaschen = [e for e in plan["eintraege"] if e["art"] == "flasche"]
        fehler_flaschen = plan_pruefen({**plan, "eintraege": flaschen})
        if fehler_flaschen:
            raise ValueError(fehler_flaschen[0][1])

    stuecke, reihenfolge = [], []
    for sorte in vorrat:
        anzahl, kh, r = sorte["anzahl"], sorte["kh_pro_stueck"], sorte["verhaeltnis"]
        if not (anzahl >= 0 and anzahl == int(anzahl) and kh > 0 and r >= 0):
            raise ValueError("Riegel/Gele: ganze Stückzahl, KH größer 0 und Verhältnis ab 0 eingeben.")
        if len(stuecke) + anzahl > MAX_STUECK:
            raise ValueError(f"Höchstens {MAX_STUECK} Riegel/Gele.")
        typ = sorte["typ"] if sorte["typ"] in ZUSATZ_TYPEN else "Sonstiges"
        for k in range(int(anzahl)):
            stueck = neuer_zusatz(typ, typ)
            stueck["kh_pro_stueck"], stueck["verhaeltnis"] = float(kh), float(r)
            stuecke.append(stueck)
            reihenfolge.append((k + 1, anzahl))

    if flaschen_aufteilen:
        kanten = [int(round(dauer * i / n / 5)) * 5 for i in range(n)] + [dauer]
        flaschen = []
        alt = next((e for e in plan["eintraege"] if e["art"] == "flasche"), None)
        for i in range(n):
            f = neue_flasche(f"Flasche {i + 1}", kanten[i], kanten[i + 1])
            if alt:  # Pulvereinstellungen übernehmen
                for feld in ("pulver_modus", "malto_kh_prozent", "fructose_kh_prozent",
                             "fertig_verhaeltnis", "fertig_kh_prozent"):
                    f[feld] = alt[feld]
            f["volumen_ml"] = float(volumen_ml)
            flaschen.append(f)

    # dieselben Abschnitte wie in plan_berechnen (Flaschengrenzen, höchstens 30 min)
    grenzen = sorted({0, dauer} | {e[feld] for e in flaschen for feld in ("start_min", "ende_min")})
    abschnitte = []
    for a, b in zip(grenzen[:-1], grenzen[1:]):
        teile = int(np.ceil((b - a) / (ABSCHNITT_MAX_H * 60)))
        abschnitte += [(a + (b - a) * j / teile, a + (b - a) * (j + 1) / teile) for j in range(teile)]

    # KH-Kurven je Stück in 5-Minuten-Schritten, zusätzlich an den Abschnittsgrenzen geteilt
    raster = np.array(sorted(set(range(0, dauer, 5)) | {u for u, _ in abschnitte} | {dauer}), dtype=float)
    laenge = np.diff(raster)
    soll = ziel * laenge / 60
    mitte = raster[:-1] + laenge / 2
    fach = np.array([(mitte >= u) & (mitte < v) for u, v in abschnitte], dtype=float)
    gewicht = fach @ laenge
    # Anteil jeder Flasche je Abschnitt (gleichmäßiges Trinken)
    dauern = np.array([f["ende_min"] - f["start_min"] for f in flaschen], dtype=float)
    A = np.array([[_ueberlappung(f["start_min"], f["ende_min"], u, v) for f in flaschen]
                  for u, v in abschnitte]).reshape(len(abschnitte), len(flaschen))
    A = A / dauern if flaschen else A
    ueberlappen = bool(((A > 0).sum(axis=1) > 1).any())

    def kurven(stueck):
        ab, bis = wirkzeit(stueck)
        zeiten = [t for t in range(0, dauer + 1, 5) if t + bis <= dauer] or [0]
        menge = zusatz_kh_gesamt(stueck)
        werte = [menge * np.diff([aufnahme_anteil(m - t, ab, bis) for m in raster]) for t in zeiten]
        return np.array(zeiten), np.array(werte)

    def fehler(essen):
        """Quadratische Abweichung; essen hat die Form (Kandidaten, Schritte)."""
        rest = (soll - essen) @ fach.T
        # KH je Flasche (nie negativ), die den Rest am besten füllen
        x = np.zeros((len(rest), len(flaschen)))
        for _ in range(20 if ueberlappen else 1):
            for i in range(len(flaschen)):
                a = A[:, i]
                offen = rest - x @ A.T + np.outer(x[:, i], a)
                x[:, i] = np.maximum(0.0, offen @ (a / gewicht) / (a @ (a / gewicht)))
        # innerhalb der Toleranz zählt die g/h-Abweichung wenig, damit Platz für gleiche Abstände bleibt
        dev = np.abs(rest - x @ A.T) / gewicht * 60
        drueber = np.maximum(0.0, dev - 0.9 * TOLERANZ_RATE)
        summe = ((INNEN_GEWICHT * dev ** 2 + AUSSEN_GEWICHT * drueber ** 2) * gewicht).sum(axis=1) / 3600
        if not flaschen:
            return summe
        # nachrangig: Flaschen ähnlich stark (keine leeren Flaschen neben randvollen)
        raten = x / dauern * dauern.mean() ** 0.5
        return summe + FLASCHEN_GEWICHT * ((raten - raten.mean(axis=1, keepdims=True)) ** 2).sum(axis=1)

    # Sorten gleichmäßig abwechseln, dann jedes Stück in seinem Fenster verschieben, bis nichts besser wird
    pos = [(k - 0.5) / anzahl for k, anzahl in reihenfolge]
    stuecke = [s for _, s in sorted(zip(pos, stuecke), key=lambda p: p[0])]
    optionen = []
    kandidaten = [kurven(s) for s in stuecke]
    # Plan: erstes Stück nach etwa einer Stunde, letztes so spät, dass es noch ankommt,
    # dazwischen gleiche Abstände
    n_st = len(stuecke)
    spaetestens = float(kandidaten[-1][0].max()) if n_st else 0.0
    start = min(ERSTES_ESSEN_MIN, spaetestens - (n_st - 1) * ENGER_ABSTAND_MIN)
    start = max(min(FRUEHESTENS_MIN, max(0.0, spaetestens - (n_st - 1) * 10)), start)
    if n_st == 1:  # ein einzelnes Stück eher in die zweite Hälfte
        start = max(min(ERSTES_ESSEN_MIN, spaetestens), 0.6 * spaetestens)
    abstand_gleich = (spaetestens - start) / (n_st - 1) if n_st > 1 else float(dauer)
    for i, (zeiten, werte) in enumerate(kandidaten):
        ideal = min(5 * round((start + i * abstand_gleich) / 5), zeiten.max()) if n_st > 1 else 5 * round(start / 5)
        # bei automatischen Flaschen genau nach Plan, bei eigenen darf an sie angepasst werden
        fenster = 0.0 if flaschen_aufteilen else FENSTER_ANTEIL_FEST * min(abstand_gleich, ERSTES_ESSEN_MIN)
        nah = np.abs(zeiten - ideal) <= fenster
        if not nah.any():
            nah = np.abs(zeiten - ideal) == np.abs(zeiten - ideal).min()
        zeiten, werte = zeiten[nah], werte[nah]
        strafe = VERTEIL_GEWICHT * ((zeiten - ideal) / max(abstand_gleich, 5.0)) ** 2
        optionen.append((zeiten, werte, strafe))
    min_abstand = max(10, int(MIN_ABSTAND_ANTEIL * dauer / max(1, len(stuecke)) / 5) * 5)

    def zu_nah(abstaende):
        """Strafe für zu dicht liegende Stücke, umso höher, je dichter."""
        return 1e3 * np.maximum(0.0, min_abstand - np.abs(abstaende)) / min_abstand

    # Verschiebt jedes Stück einzeln, solange es besser wird. Mehrere Startpunkte
    # (Wunschzeitpunkte, dann zufällige mit festem Startwert) gegen schlechte Zwischenlösungen.
    def verbessern(wahl):
        gesamt = sum((o[1][w] for o, w in zip(optionen, wahl)), np.zeros(len(laenge)))
        for _ in range(20):
            geaendert = False
            for i, (zeiten, werte, abstand) in enumerate(optionen):
                gesamt = gesamt - werte[wahl[i]]
                bewertung = fehler(gesamt + werte) + abstand
                belegt = [optionen[j][0][w] for j, w in enumerate(wahl) if j != i]
                # Abstand halten statt Riegel aneinanderzureihen
                bewertung = bewertung + sum((zu_nah(zeiten - b) for b in belegt), 0.0)
                neu = int(np.argmin(bewertung))
                if bewertung[neu] < bewertung[wahl[i]] - 1e-9:
                    geaendert = True
                    wahl[i] = neu
                gesamt = gesamt + werte[wahl[i]]
            if not geaendert:
                break
        zeiten = sorted(o[0][w] for o, w in zip(optionen, wahl))
        wert = float(fehler(gesamt[None])[0]) + sum(o[2][w] for o, w in zip(optionen, wahl))
        return wert + sum(float(zu_nah(b - a)) for i, a in enumerate(zeiten) for b in zeiten[i + 1:]), wahl

    zufall = np.random.default_rng(1)
    starts = [[int(np.argmin(abstand)) for _, _, abstand in optionen]]
    for _ in range(max(3, 150 // max(1, len(stuecke)))):
        starts.append([int(zufall.integers(len(zeiten))) for zeiten, _, _ in optionen])
    wahl = min((verbessern(start) for start in starts), key=lambda p: p[0])[1]
    for s, (zeiten, _, _), w in zip(stuecke, optionen, wahl):
        s["start_min"] = int(zeiten[w])
    stuecke.sort(key=lambda s: s["start_min"])
    zaehler = {}
    for s in stuecke:
        zaehler[s["typ"]] = zaehler.get(s["typ"], 0) + 1
        s["name"] = f"{s['typ']} {zaehler[s['typ']]}"
    return {**plan, "eintraege": flaschen + stuecke}


# ---------------------------------------------------------------------------
# Planberechnung
# ---------------------------------------------------------------------------

def _ueberlappung(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def plan_berechnen(plan):
    """Berechnet Flaschenmengen, Abschnittsbilanz und Hinweise.

    Prioritäten der Verteilung (deterministisch):
      1. Gesamtziel: Flaschen liefern genau Ziel - Riegel/Gele (nie negativ).
      2. KH-Ziel je Abschnitt so genau wie möglich (gewichtete kleinste Quadrate).
      3. Gleichzeitige Flaschen bei sonst gleichen Bedingungen nach Volumen.
      4. Fruktose-Mindestmenge je Abschnitt so gut wie möglich.
      5. In Selbstmischungen nur die zusätzlich nötige Fruktose.
    """
    fehler = plan_pruefen(plan)
    if fehler:
        return {"gueltig": False, "fehler": fehler}

    D = fahrt_minuten(plan) / 60
    c = float(plan["carbs_pro_stunde"])
    r_ziel = ziel_verhaeltnis(plan)
    k_ziel = fruktose_anteil(r_ziel)
    T = c * D
    F_min = T * k_ziel

    flaschen = [e for e in plan["eintraege"] if e["art"] == "flasche"]
    zusaetze = [e for e in plan["eintraege"] if e["art"] == "zusatz"]

    # Abschnitte an allen Flaschen-Start-/Endzeiten, höchstens ABSCHNITT_MAX_H lang
    grenzen = {0.0, D}
    for e in flaschen:
        grenzen.update((e["start_min"] / 60, e["ende_min"] / 60))
    grenzen = sorted(grenzen)
    abschnitte = []
    for a, b in zip(grenzen[:-1], grenzen[1:]):
        if b - a <= 1e-12:
            continue
        teile = int(np.ceil((b - a) / ABSCHNITT_MAX_H - 1e-9))
        abschnitte += [(a + (b - a) * j / teile, a + (b - a) * (j + 1) / teile) for j in range(teile)]
    L = np.array([b - a for a, b in abschnitte])
    K = len(abschnitte)

    # Riegel/Gele: zu einem Zeitpunkt gegessen, verzögerte Aufnahme
    z_kh = np.zeros(K)
    z_fr = np.zeros(K)
    zusatz_ergebnisse = {}
    z_je = {}  # KH je Riegel/Gel und Abschnitt
    for e in zusaetze:
        menge = zusatz_kh_gesamt(e)
        anteil_fr = fruktose_anteil(e["verhaeltnis"])
        ab, bis = wirkzeit(e)
        angekommen = lambda h: aufnahme_anteil(h * 60 - e["start_min"], ab, bis)
        z_je[e["id"]] = menge * np.array([angekommen(b) - angekommen(a) for a, b in abschnitte])
        z_kh += z_je[e["id"]]
        z_fr += z_je[e["id"]] * anteil_fr
        in_fahrt = menge * angekommen(D)
        zusatz_ergebnisse[e["id"]] = {
            "kh": menge, "fruktose": menge * anteil_fr, "glukose": menge * (1 - anteil_fr),
            "kh_fahrt": in_fahrt, "kh_danach": menge - in_fahrt,
            "blut_von_min": e["start_min"] + ab, "blut_bis_min": e["start_min"] + bis,
            "verbraucht_bis_min": e["start_min"] + bis + NACHLAUF_MIN,
        }
    Q = float(z_kh.sum())

    # Flaschen: Anteil je Abschnitt (gleichmäßiges Trinken)
    n = len(flaschen)
    A = np.zeros((K, n))
    for i, e in enumerate(flaschen):
        s, t = e["start_min"] / 60, e["ende_min"] / 60
        for k, (a, b) in enumerate(abschnitte):
            A[k, i] = _ueberlappung(s, t, a, b) / (t - s)
    volumen = np.array([e["volumen_ml"] for e in flaschen], dtype=float)
    selbst = [i for i, e in enumerate(flaschen) if e["pulver_modus"] == "selbst"]
    kappa = np.array([fruktose_anteil(e["fertig_verhaeltnis"]) if e["pulver_modus"] == "fertig" else 0.0
                      for e in flaschen])

    R = max(0.0, T - Q)
    ziel_kh = c * L
    ziel_fr = ziel_kh * k_ziel
    W = np.diag(1 / L)
    hinweise = []
    naeherung = False

    x = np.zeros(n)
    if n and R > 0:
        w_vol = volumen.mean() / volumen / D
        # Phase 1: KH je Abschnitt, Gesamtsumme fest, Volumen als Gleichstand-Regel
        H = 2 * (A.T @ W @ A + 1e-6 * np.diag(w_vol))
        g = 2 * A.T @ W @ (z_kh - ziel_kh)
        x0 = R * volumen / volumen.sum()
        x, ok = _qp_loesen(H, g, np.ones((1, n)), np.eye(n), np.zeros(n), x0)
        naeherung |= not ok
        x = np.maximum(x, 0.0)
        x *= R / x.sum()

    y = np.zeros(n)  # Fruktose-KH je Flasche
    m = len(selbst)
    if n and k_ziel > 0 and x.sum() > 0:
        # je Abschnitt noch fehlende Fruktose, bezogen auf die KH, die dort wirklich ankommen
        bedarf = k_ziel * (z_kh + A @ x) - z_fr

        def fruktose_phase(x_fest, y_start):
            """Phase 2: Fruktose-Fehlbetrag je Abschnitt minimieren (x fest)."""
            fest = A @ (kappa * x_fest)
            As = A[:, selbst]
            # Variablen [y_selbst (m), u (K)]
            Hm = np.zeros((m + K, m + K))
            Hm[:m, :m] = 2e-6 * np.diag(volumen[selbst].mean() / volumen[selbst] / D) if m else 0
            Hm[m:, m:] = 2 * W
            gm = np.zeros(m + K)
            G = np.vstack([
                np.hstack([As, np.eye(K)]),                     # Fruktose + u >= Bedarf
                np.hstack([np.zeros((K, m)), np.eye(K)]),       # u >= 0
                np.hstack([np.eye(m), np.zeros((m, K))]),       # y >= 0
                np.hstack([-np.eye(m), np.zeros((m, K))]),      # y <= x
            ])
            hv = np.concatenate([bedarf - fest, np.zeros(K), np.zeros(m), -x_fest[selbst]])
            u0 = np.maximum(0.0, bedarf - fest - As @ y_start)
            z, ok = _qp_loesen(Hm, gm, None, G, hv, np.concatenate([y_start, u0]))
            return z[:m], np.maximum(z[m:], 0.0), ok

        y_s, u, ok = fruktose_phase(x, np.zeros(m))
        naeherung |= not ok

        # Phase 2b: Nur falls Fruktose fehlt, KH zwischen gleichwertigen Flaschen
        # verschieben (KH je Abschnitt bleiben exakt gleich).
        if u.sum() > TOLERANZ_G and n >= 2:
            As = A[:, selbst]
            nv = n + m + K
            Hb = np.zeros((nv, nv))
            Hb[:n, :n] = 2e-6 * np.diag(volumen.mean() / volumen / D)
            if m:
                Hb[n:n + m, n:n + m] = 2e-6 * np.diag(volumen[selbst].mean() / volumen[selbst] / D)
            Hb[n + m:, n + m:] = 2 * W
            A_eq = np.vstack([A, np.ones((1, n))])
            A_eq = np.hstack([A_eq, np.zeros((A_eq.shape[0], m + K))])
            sel = np.zeros((m, n))
            for j, i in enumerate(selbst):
                sel[j, i] = 1.0
            G = np.vstack([
                np.hstack([A * kappa, As, np.eye(K)]),
                np.hstack([np.zeros((K, n + m)), np.eye(K)]),
                np.hstack([np.eye(n), np.zeros((n, m + K))]),
                np.hstack([np.zeros((m, n)), np.eye(m), np.zeros((m, K))]),
                np.hstack([sel, -np.eye(m), np.zeros((m, K))]),
            ])
            hv = np.concatenate([bedarf, np.zeros(K), np.zeros(n), np.zeros(m), np.zeros(m)])
            z, ok = _qp_loesen(Hb, np.zeros(nv), A_eq, G, hv, np.concatenate([x, y_s, u]))
            if ok and np.maximum(z[n + m:], 0).sum() < u.sum() - TOLERANZ_G:
                x = np.maximum(z[:n], 0.0)
                x *= R / x.sum()
                y_s, u, ok = fruktose_phase(x, np.minimum(np.maximum(z[n:n + m], 0), x[selbst]))
            naeherung |= not ok

        # Phase 3: nur notwendige Fruktose in Selbstmischungen (x fest)
        if m:
            fest = A @ (kappa * x)
            As = A[:, selbst]
            Hc = 2e-8 * np.diag(volumen[selbst].mean() / volumen[selbst] / D)
            gc = np.ones(m)
            G = np.vstack([As, np.eye(m), -np.eye(m)])
            hv = np.concatenate([bedarf - fest - u * (1 + 1e-9) - 1e-9, np.zeros(m), -x[selbst]])
            y_c, ok = _qp_loesen(Hc, gc, None, G, hv, y_s)
            naeherung |= not ok
            y_s = np.clip(y_c, 0.0, x[selbst])
        for j, i in enumerate(selbst):
            y[i] = y_s[j]
    x[x < TOLERANZ_G] = 0.0
    if R > 0 and x.sum() > 0:
        x *= R / x.sum()  # Gesamtsumme nach dem Abschneiden kleiner Reste exakt halten
    for i in range(n):
        y[i] = kappa[i] * x[i] if flaschen[i]["pulver_modus"] == "fertig" else min(y[i], x[i])
    y[y < TOLERANZ_G] = 0.0

    # Ergebnisse je Flasche
    flaschen_ergebnisse = {}
    for i, e in enumerate(flaschen):
        dauer_h = (e["ende_min"] - e["start_min"]) / 60
        erg = {
            "kh": x[i], "fruktose": y[i], "glukose": x[i] - y[i], "rate": x[i] / dauer_h,
            "konzentration": konzentration_berechnen(x[i], e["volumen_ml"]),
            "verhaeltnis": (y[i] / (x[i] - y[i])) if x[i] - y[i] > TOLERANZ_G else None,
        }
        if e["pulver_modus"] == "selbst":
            erg["malto_pulver"] = pulver_menge(x[i] - y[i], e["malto_kh_prozent"])
            erg["fructose_pulver"] = pulver_menge(y[i], e["fructose_kh_prozent"])
            erg["pulver_gesamt"] = erg["malto_pulver"] + erg["fructose_pulver"]
        else:
            erg["fertig_pulver"] = pulver_menge(x[i], e["fertig_kh_prozent"])
            erg["pulver_gesamt"] = erg["fertig_pulver"]
        flaschen_ergebnisse[e["id"]] = erg

    # Abschnittsbilanz
    fl_kh = A @ x
    fl_fr = A @ y
    ist_kh = z_kh + fl_kh
    ist_fr = z_fr + fl_fr
    bilanz = []
    for k, (a, b) in enumerate(abschnitte):
        aktiv = [e["name"] for i, e in enumerate(flaschen) if A[k, i] > 0]
        aktiv += [e["name"] for e in zusaetze if z_je[e["id"]][k] > 0.5]
        rate = ist_kh[k] / L[k]
        bilanz.append({
            "start_min": a * 60, "ende_min": b * 60, "aktiv": aktiv,
            "soll_kh": ziel_kh[k], "ist_kh": ist_kh[k], "riegel_kh": z_kh[k], "flaschen_kh": fl_kh[k],
            "rate": rate, "abweichung_rate": rate - c,
            "abweicht": abs(rate - c) > TOLERANZ_RATE,
            "min_fruktose": ist_kh[k] * k_ziel, "ist_fruktose": ist_fr[k],
            "fruktose_fehlt": max(0.0, ist_kh[k] * k_ziel - ist_fr[k]),
            "luecke": not aktiv,
        })

    # Hinweise
    def mm(v):
        return f"{v:g}"

    kh_gesamt = Q + x.sum()
    fr_gesamt = z_fr.sum() + y.sum()
    if n == 0 and Q < T - TOLERANZ_G:
        hinweise.append(("fehler", f"Keine Flasche angelegt: Es fehlen {T - Q:.1f} g KH zum Ziel von {T:.1f} g."))
    if Q > T + TOLERANZ_G:
        hinweise.append(("warnung", f"Riegel/Gele liefern allein {Q:.1f} g KH und liegen {Q - T:.1f} g über dem "
                                    f"Ziel von {T:.1f} g. Die Flaschen enthalten keine KH (nur Wasser)."))
    for e in zusaetze:
        rest = zusatz_ergebnisse[e["id"]]["kh_danach"]
        if rest > 1:
            hinweise.append(("warnung", f"{e['name']}: {rest:.0f} g KH kommen erst nach Fahrtende an "
                                        f"und zählen nicht. Früher essen."))
    for ab in bilanz:
        zeit = f"{mm(round(ab['start_min'], 1))}–{mm(round(ab['ende_min'], 1))} min"
        if ab["luecke"]:
            hinweise.append(("warnung", f"Versorgungslücke {zeit}: kein Eintrag aktiv, "
                                        f"es fehlen {ab['soll_kh']:.1f} g KH."))
        elif ab["abweicht"]:
            art = "Überversorgung" if ab["abweichung_rate"] > 0 else "Unterversorgung"
            hinweise.append(("warnung", f"{art} {zeit}: {ab['rate']:.1f} g/h statt {c:g} g/h "
                                        f"({ab['abweichung_rate']:+.1f} g/h)."))
        if ab["fruktose_fehlt"] > TOLERANZ_FRUKTOSE:
            hinweise.append(("warnung", f"Fruktose {zeit}: {ab['ist_fruktose']:.1f} g statt mindestens "
                                        f"{ab['min_fruktose']:.1f} g (fehlen {ab['fruktose_fehlt']:.1f} g)."))
    if any(ab["luecke"] or ab["abweicht"] for ab in bilanz):
        hinweise.append(("info", "Das g/h-Ziel ist nicht in jedem Abschnitt erreichbar. Passe die Flaschenzeiten "
                                 "oder Essenszeitpunkte an."))
    if fr_gesamt < F_min - TOLERANZ_FRUKTOSE:
        hinweise.append(("warnung", f"Fruktose gesamt {fr_gesamt:.1f} g liegt unter der Mindestmenge "
                                    f"{F_min:.1f} g (Ziel {verhaeltnis_text(r_ziel)})."))
    for i, e in enumerate(flaschen):
        if e["pulver_modus"] == "fertig" and kappa[i] < k_ziel - 1e-9 and x[i] > 0:
            betroffen = any(A[k, i] > 0 and bilanz[k]["fruktose_fehlt"] > TOLERANZ_FRUKTOSE for k in range(K))
            if betroffen:
                hinweise.append(("warnung", f"{e['name']}: Fertigpulver mit {verhaeltnis_text(e['fertig_verhaeltnis'])} "
                                            f"enthält weniger Fruktose als das Ziel {verhaeltnis_text(r_ziel)}. "
                                            f"Selbstmischung, ein anderes Pulver oder fruktosehaltige Riegel/Gele wählen."))
    for i, e in enumerate(flaschen):
        if R > 0 and x[i] == 0:
            hinweise.append(("info", f"{e['name']}: Keine KH nötig – nur Wasser."))
    if naeherung:
        hinweise.append(("warnung", "Die Verteilung konnte numerisch nur näherungsweise bestimmt werden."))

    return {
        "gueltig": True, "fehler": [],
        "ziel_kh": T, "ziel_verhaeltnis": r_ziel, "min_fruktose": F_min,
        "kh_gesamt": kh_gesamt, "fruktose_gesamt": fr_gesamt, "glukose_gesamt": kh_gesamt - fr_gesamt,
        "zusatz_kh": Q, "flaschen_kh": float(x.sum()), "ueberschuss": max(0.0, Q - T),
        "fehlbetrag": max(0.0, T - kh_gesamt),
        "flaschen": flaschen_ergebnisse, "zusaetze": zusatz_ergebnisse,
        "abschnitte": bilanz, "hinweise": hinweise,
    }
