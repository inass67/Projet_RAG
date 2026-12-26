"""Réponse courte : un petit paragraphe en français, pour les messageries et la voix.

Sans modèle de langage, le paragraphe est assemblé UNIQUEMENT avec les mots des sources autorisées déjà retenues par
l'agent (lignes de tableau, procédures, phrases) : rien n'est ajouté. Avec un modèle, sa réponse est nettoyée et raccourcie.
La réponse complète, avec toutes ses citations, reste dans « answer ».
"""
from __future__ import annotations

import re
import unicodedata
from typing import Optional

from ..retrieval.text_utils import codes

MAX_CHARS = 480
TROUBLE_RE = re.compile(r"panne|sympt|probl[èe]me|d[ée]faut|indisponible|d[ée]grad|marche pas|fonctionne pas|satur|lent", re.I)
BOILERPLATE_RE = re.compile(r"document_id|sont fictifs|document p[ée]dagogique", re.I)
COLOR_RE = re.compile(r"\b(orange|rouge|verte?)\b", re.I)
MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
# le manuel est écrit sans accents : on les rétablit pour la lecture et pour la voix
ACCENTS = {a: b for a, b in (x.split(":") for x in (
    "degrade:dégradé degradee:dégradée etat:état etats:états verifier:vérifier capacite:capacité pre-alerte:pré-alerte "
    "controleur:contrôleur controleurs:contrôleurs controle:contrôle prioritaire:prioritaire evenement:événement preventive:préventive generees:générées evenementielle:événementielle capacites:capacités similarite:similarité "
    "evenements:événements procedure:procédure reference:référence schema:schéma schemas:schémas modele:modèle "
    "operation:opération autorise:autorisé autorises:autorisés autorisees:autorisées declenche:déclenché element:élément "
    "elements:éléments cote:côté regles:règles visibilite:visibilité identifie:identifie acces:accès protege:protégé "
    "details:détails specifies:spécifiés donnees:données independants:indépendants independantes:indépendantes "
    "conceptuelle:conceptuelle disponibilite:disponibilité connectivite:connectivité equipement:équipement "
    "equipe:équipe affecte:affecté approuvees:approuvées approuves:approuvés numeros:numéros serie:série "
    "existence:existence preparer:préparer creer:créer creation:création apres:après perimetre:périmètre "
    "anterieures:antérieures preciser:préciser hypotheses:hypothèses requise:requise recurrence:récurrence "
    "presence:présence dependent:dépendent significations:significations allume:allumé systeme:système "
    "expose:exposé hotes:hôtes hote:hôte integrite:intégrité arreter:arrêter automatise:automatisé habilite:habilité "
    "executer:exécuter precede:précède declare:déclaré imposee:imposée defaut:défaut reel:réel extrapoler:extrapoler "
    "integres:intégrés journaux:journaux reponse:réponse reponses:réponses basculement:basculement gere:géré "
    "fictive:fictive materiel:matériel necessaire:nécessaire securite:sécurité reseau:réseau numero:numéro "
    "requete:requête deja:déjà tres:très meme:même etre:être").split())}
SKIP_COLUMNS = {"question", "exemple", "contenu"}   # tableaux de travail du manuel : pas une réponse
HISTORY_RE = re.compile(r"histori|ant[ée]c[ée]dent|d[ée]j[àa]|incident|interventions?\b|\bINC-", re.I)
HOW_RE = re.compile(r"\b(comment|proc[ée]dure|que faire|faut[- ]il|[ée]tapes?|remplacer|v[ée]rifier|diagnosti)", re.I)
STOP = set("le la les un une des du de d l et ou a au aux en dans sur pour par que qui quoi quel quelle quels quelles est "
           "sont ce cet cette il elle signifie signifier veut dire alarme alarmes code codes comment faire faut peut puis je "
           "tu vous mon ma mes donne moi explique c s si se sa son avec fonctionne role avant apres".split())


def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(c))


def _words(text: str) -> set[str]:
    """Débuts de mots porteurs de sens, sans accent : « approuver » et « approbation » se rejoignent."""
    found = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", _plain(text))
    found += [part for w in found if "-" in w for part in w.split("-") if not part.isdigit()]
    return {w if any(c.isdigit() for c in w) else w[:5].rstrip("sx") for w in found if w not in STOP and len(w) > 1}


def accents(text: str) -> str:
    def fix(m: re.Match) -> str:
        w = m[0]
        good = ACCENTS.get(w.lower())
        return w if good is None else good[0].upper() + good[1:] if w[0].isupper() else good

    text = re.sub(r"[A-Za-z]+(?:-[a-z]+)*", fix, text.replace("’", "'"))
    text = re.sub(r"\ba (?=(?:l'|la\b|un\b|une\b|chaud\b|identifier\b|deux\b|\d))", "à ", text)
    return re.sub(r"\s+", " ", text).strip()


def _low(text: str) -> str:
    """Minuscule initiale, sauf pour un sigle ou un code (FC, HBA1)."""
    return text[:1].lower() + text[1:] if len(text) > 1 and text[1].islower() else text


def _sentence(text: str) -> str:
    text = text.strip(" ;,.…")
    return text[:1].upper() + text[1:] + "." if text else ""


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " et " + items[-1] if items else ""


def french_date(value: str) -> str:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", value or "")
    return f"{int(m[3])}{'er' if int(m[3]) == 1 else ''} {MONTHS[int(m[2]) - 1]} {m[1]}" if m and 1 <= int(m[2]) <= 12 else value


def shorten(text: str, limit: int = MAX_CHARS) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = max(text.rfind(p, 0, limit) for p in (". ", " ! ", " ? "))
    return text[: cut + 1] if cut > limit // 3 else text[: text.rfind(" ", 0, limit)].rstrip(" ,;:") + "…"


# ---- Sources -> éléments simples ----------------------------------------------------
def _rows(element) -> list[dict[str, str]]:
    body = element.body()
    if element.element_type == "table_row" and " — " in body:
        return [dict(p.split(": ", 1) for p in re.split(r"(?<! );\s+(?=[^;:]+: )", body.split(" — ", 1)[1]) if ": " in p)]
    if element.element_type == "table":
        lines = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in body.splitlines()
                 if ln.strip().startswith("|") and "---" not in ln]
        return [dict(zip(lines[0], ln)) for ln in lines[1:]] if len(lines) > 1 else []
    return []


def _row_text(row: dict[str, str]) -> str:
    """Phrase construite à partir d'une ligne de tableau : colonnes connues, sinon « nom : valeur »."""
    cols = {_plain(k): accents(v) for k, v in row.items()}
    if SKIP_COLUMNS & set(cols):
        return ""
    keys = list(cols)
    if "code" in cols and len(keys) >= 3:
        state = f" (état {cols['etat'].lower()})" if cols.get("etat") else ""
        meaning = next((v for k, v in cols.items() if k.startswith("signification")), cols[keys[-1]])
        todo = next((v for k, v in cols.items() if k.startswith("reponse")), "")
        text = f"L'alarme {cols['code']}{state} signifie : {_low(meaning)}."
        return f"{text} À faire selon le manuel : {_low(todo)}." if todo else text
    if "ticket" in cols:
        seen, _, after = cols.get("observation / suite", "").partition(" ; ")
        return (f"{cols.get('actif', '')} : le ticket {cols['ticket']} du {french_date(cols.get('date', ''))} signale : "
                f"{_low(seen)}" + (f" (suite : {_low(after)})." if after else "."))
    if "terme" in cols:
        definition, _, check = cols[keys[1]].partition(" ; ")
        return f"{cols['terme']} : {_low(definition)}." + (f" À vérifier : {_low(check)}." if check else "")
    if "element" in cols:
        return f"{cols['element']} : symptôme possible, {_low(cols[keys[1]])}. À vérifier : {_low(cols[keys[-1]])}."
    if len(keys) == 2:
        return f"{cols[keys[0]]} : {_low(cols[keys[1]])}."
    return _sentence(", ".join(f"{accents(k).lower()} : {v}" for k, v in zip(row, cols.values())))


def _procedure(element) -> str:
    steps = [_low(accents(s).rstrip(" .")) for s in re.split(r"(?:^|\s)\d\.\s+", element.body().replace("\n", " ")) if s.strip()]
    if len(steps) < 3:
        return ""
    steps[-1] = steps[-1].split(". ")[0]
    return f"Selon la procédure {element.label or 'du manuel'}, il faut {_join(steps)}."


def _candidates(question: str, hits: list) -> list[tuple[float, str, object]]:
    asked, asked_codes, how = _words(question), codes(question), bool(HOW_RE.search(question))
    out = []

    def add(text: str, e, bonus: float, rank: int, raw: str = "") -> None:
        if text:
            overlap = asked & _words(f"{raw or text} {e.label or ''}")
            score = len(overlap) + 3 * len(asked_codes & codes(f"{raw or text} {e.label or ''}")) - 0.05 * rank
            out.append((score + (bonus if overlap or asked_codes else bonus / 3), text, e))

    for rank, e in enumerate(hits):
        if e.element_type in ("table", "table_row"):
            for row in _rows(e):
                first = next(iter(row.values()), "")
                text = _row_text(row)
                names = [_plain(k) for k in row]
                bonus = 1.2 if _words(first) & asked else 0
                if "element" in names:   # symptômes d'un composant : utile seulement si on parle d'une panne
                    bonus = 0.5 if TROUBLE_RE.search(question) else -1.5
                elif "code" in names:
                    bonus = 1.2 if re.search(r"alarm|alert|voyant|que faire", question, re.I) else -0.6
                add(text, e, bonus, rank, " ".join(row.values()))
        elif e.element_type == "figure":
            m = re.search(r"Légende\s*:\s*(.+?)(?:\.\.|\.? Texte lu|$)", e.body().replace("\n", " "))
            if m:
                add(_sentence(accents(m[1])), e, -0.8, rank)
        else:
            if e.page == 1 or BOILERPLATE_RE.search(e.body()):   # couverture, mentions sur le document lui-même
                continue
            steps = _procedure(e)
            if steps:
                add(steps, e, 1.2 if how else -3, rank)
                continue
            sentences = [s for s in re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-Ü])", e.body().replace("\n", " "))
                         if not re.match(r"\s*(Exemple de question|R[ée]f[ée]rence|FIG-\d|«)", s) and "?" not in s]
            if sentences:
                add(accents(" ".join(sentences)), e, 0.6 if how and (e.label or "").startswith(("DISC", "PROC", "DIAG")) else 0.3,
                    rank)
    return sorted(out, key=lambda c: -c[0])


def _source(e) -> str:
    return f"manuel, page {e.page}" if e.document_id == "SAN-MAN-001" else f"{e.document_id}, page {e.page}"


def _history(history: list[dict]) -> str:
    items = [h for h in history if h.get("pertinent")][:2]
    said = []
    for h in items:
        seen, _, after = accents(h.get("observation") or h.get("title") or "").partition(" ; ")
        said.append(f"{h.get('ticket_id')} du {french_date(h.get('date') or '')}"
                    + (f" ({h['asset']})" if h.get("asset") else "") + f" : {_low(seen)}" + (f", {_low(after)}" if after else ""))
    if not said:
        return ""
    return ("Un antécédent est enregistré : le ticket " if len(said) == 1 else "Deux antécédents sont enregistrés : ") + \
        " ; ".join(said) + "."


def wider_queries(question: str) -> list[str]:
    """Recherches complémentaires : la question, et le tableau qui y répond quand elle porte sur une liste."""
    out = [question]
    if not codes(question):
        if re.search(r"alarm|alert|voyant|\bled\b", question, re.I):
            out.append("tableau ALARM-TAB-01 code état signification alarme")
        if re.search(r"ticket", question, re.I):
            out.append("procédure étapes brouillon de ticket approbation")
        if re.search(r"composants|architecture|[ée]l[ée]ments", question, re.I):
            out.append("baie de stockage contrôleurs fabrics hôtes volumes")
        if re.search(r"incidents|interventions|tickets|historique", question, re.I):
            out.append("tableau ticket date actif observation INC-104 INC-117")
    return out


def short_answer(question: str, answer: str, mode: Optional[str], hits: list, history: list[dict]) -> tuple[str, str]:
    """(paragraphe, source). « hits » : éléments autorisés, déjà filtrés et classés par l'agent."""
    if mode != "extractive":
        text = re.sub(r"\s*\[[SH]\d+\]", "", answer or "")
        text = re.sub(r"[*_#`]+", "", re.sub(r"(?m)^\s*[-•]\s+", "", text))
        text = shorten(re.sub(r"\s+([.,])", r"\1", " ".join(text.split())))
        return text, _source(hits[0]) if hits and text and mode == "llm" else ""
    past = _history(history)
    if past and HISTORY_RE.search(question) and not codes(question) - codes(" ".join(str(h.get("asset")) for h in history)):
        return shorten(past), "historique des interventions"
    if HISTORY_RE.search(question) and history and not past and not codes(question):
        rows = [f"{h.get('ticket_id')} ({h.get('asset') or 'sans composant'}, {french_date(h.get('date') or '')})" for h in history[:4]]
        return shorten(f"Les interventions enregistrées sont {_join(rows)}."), "historique des interventions"
    table = next((e for e in hits if e.element_type == "table" and "Code" in e.body() and "Etat" in e.body()), None)
    if table and not codes(question) and re.search(r"\b(alarmes|alertes|codes)\b", question, re.I):
        rows = [{_plain(k): accents(v) for k, v in r.items()} for r in _rows(table)]
        said = [f"{r['code']} ({r['etat'].lower()}), {_low(next((v for k, v in r.items() if k.startswith('signification')), ''))}"
                for r in rows if r.get("code") and r.get("etat")]
        if said and not COLOR_RE.search(question):
            return shorten(f"Le manuel décrit {len(said)} alarmes : {' ; '.join(said)}."), _source(table)
    color = COLOR_RE.search(question)
    if table and color and not codes(question) and not past:
        wanted = _plain(color[1])[:4]
        rows = [{_plain(k): accents(v) for k, v in r.items()} for r in _rows(table)]
        said = [f"{r['code']} ({_low(next((v for k, v in r.items() if k.startswith('signification')), ''))})"
                for r in rows if _plain(r.get("etat", "")).startswith(wanted)]
        if len(said) > 1:
            return shorten(f"La couleur seule ne suffit pas à identifier la cause. Un voyant {color[1].lower()} peut correspondre "
                           f"à {_join(said)}. Quel code d'alarme est affiché ?"), _source(table)
    incidents = [r for e in hits if e.element_type == "table" for r in _rows(e) if "Ticket" in r]
    if incidents and not codes(question) and re.search(r"\b(incidents|interventions|tickets|historique)\b", question, re.I):
        said = [f"{r['Ticket']} ({_low(accents(r.get('Actif', '')))}, {french_date(r.get('Date', ''))})" for r in incidents]
        return shorten(f"Le manuel enregistre {len(said)} incidents : {_join(said)}."), \
            _source(next(e for e in hits if "INC-" in e.body() and e.element_type == "table"))
    found = _candidates(question, hits)
    if not found:
        return (past, "historique des interventions") if past else ("", "")
    score, text, element = found[0]
    # deux codes demandés : une phrase pour chacun
    texts, used = [text], [element]
    for code in sorted(codes(question) - codes(text)):
        other = next((c for c in found if code in codes(c[1])), None)
        if other:
            texts.append(other[1])
            used.append(other[2])
    if past:
        texts.append(past)
    if len(codes(question)) > 1:
        texts.sort()
    pages = list(dict.fromkeys(_source(e) for e in used))
    return shorten(" ".join(texts)), " ; ".join(pages)
