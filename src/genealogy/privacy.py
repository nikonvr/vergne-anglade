"""Personnes peut-être en vie : elles ne figurent pas sur la page publique.

Décision du propriétaire du 29 décembre 2026 (AGENTS.md § 2.2). La page publiait auparavant
les dates et les lieux de naissance de personnes nées jusqu'en 1994.

Le fonds signale rarement qu'une personne est en vie : il se contente de ne pas donner son
décès. Le doute profite donc à la personne. Sans décès connu, elle est publiée seulement si
le fonds PROUVE qu'elle est née il y a plus de MAX_LIFESPAN ans, par sa propre date ou par
celles de ses parents et de ses enfants. Un filtre sur la seule date de naissance laissait
passer une mère sans date dont l'enfant est né en 1951.
"""

import datetime
import logging
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set, Tuple

from src.core.models import Act, Person
from src.genealogy.variants import normalize_surname

logger = logging.getLogger("certus.privacy")

MAX_LIFESPAN = 120
# Bornes volontairement larges : elles servent à prouver une ancienneté, pas à estimer un âge.
MIN_PARENT_AGE = 12
MAX_PARENT_AGE = 90

_PARENT_ROLES = ("père", "pere", "father", "mère", "mere", "mother")
_CHILD_ROLES = ("enfant", "child")
_YEAR_RE = re.compile(r"\b(1[0-9]{3}|20[0-9]{2})\b")
# « AFT 1850 » ou « FROM 1850 » ne disent pas avant quand : aucune ancienneté n'est prouvée.
_OPEN_ENDED_RE = re.compile(r"^\s*(AFT|FROM)\b(?!.*\bTO\b)", re.IGNORECASE)


@dataclass
class Vital:
    """Ce que le fonds sait d'une personne, réduit au nécessaire pour décider."""

    born_by: Optional[int] = None  # année avant la fin de laquelle la naissance est certaine
    died_by: Optional[int] = None
    deceased: bool = False


def latest_year(date: Optional[str]) -> Optional[int]:
    """Année la plus tardive compatible avec une date GEDCOM, ou None si rien ne la borne."""
    if not date or _OPEN_ENDED_RE.search(date):
        return None
    years = [int(year) for year in _YEAR_RE.findall(date)]
    return max(years) if years else None


def _earliest(*years: Optional[int]) -> Optional[int]:
    known = [year for year in years if year is not None]
    return min(known) if known else None


def possibly_living(
    people: Dict[str, Vital], filiations: Iterable[Tuple[str, str]], year: Optional[int] = None
) -> Set[str]:
    """Identifiants des personnes peut-être en vie. filiations : couples (parent, enfant)."""
    limit = (year or datetime.date.today().year) - MAX_LIFESPAN
    links = [(p, c) for p, c in filiations if p in people and c in people]
    born_by = {key: vital.born_by for key, vital in people.items()}

    # Une ancienneté prouvée se transmet de proche en proche. Les bornes ne font que
    # diminuer ; le nombre de passages est limité pour rester sûr si le fonds a un cycle.
    for _ in range(len(people)):
        changed = False
        for parent, child in links:
            from_child = born_by[child] - MIN_PARENT_AGE if born_by[child] is not None else None
            from_parent = born_by[parent] + MAX_PARENT_AGE if born_by[parent] is not None else None
            died = people[parent].died_by
            for key, bound in (
                (parent, _earliest(born_by[parent], from_child)),
                (child, _earliest(born_by[child], from_parent, died + 1 if died else None)),
            ):
                if bound != born_by[key]:
                    born_by[key] = bound
                    changed = True
        if not changed:
            break

    return {
        key
        for key, vital in people.items()
        if not vital.deceased and (born_by[key] is None or born_by[key] >= limit)
    }


def _key(person: Person) -> str:
    """Identité d'une mention : source_id s'il existe (R3), sinon nom, prénom et naissance."""
    if person.source_id:
        return person.source_id
    return "|".join(
        (
            normalize_surname(person.last_name) or "",
            normalize_surname(person.first_name) or "",
            str(latest_year(person.birth_date) or ""),
        )
    )


def _collect(acts: List[Act]) -> Tuple[Dict[str, Vital], List[Tuple[str, str]]]:
    people: Dict[str, Vital] = {}
    filiations: List[Tuple[str, str]] = []
    for act in acts:
        parents = [_key(p) for p in act.persons if (p.role or "").lower() in _PARENT_ROLES]
        children = [_key(p) for p in act.persons if (p.role or "").lower() in _CHILD_ROLES]
        filiations.extend((parent, child) for parent in parents for child in children)
        for person in act.persons:
            vital = people.setdefault(_key(person), Vital())
            # Être nommé dans un acte daté prouve que l'on était né à cette date.
            vital.born_by = _earliest(
                vital.born_by, latest_year(person.birth_date), latest_year(act.date)
            )
            vital.died_by = _earliest(vital.died_by, latest_year(person.death_date))
            vital.deceased = vital.deceased or bool(person.death_date or person.death_place)
    return people, filiations


def withhold_possibly_living(
    acts: List[Act], year: Optional[int] = None
) -> Tuple[List[Act], Set[str]]:
    """Retire des actes les personnes peut-être en vie. Retourne les actes et les retirés.

    Un acte dont le sujet est retiré disparaît avec lui, car sa date, son lieu et son texte le
    décrivent. Garder un acte par enfant retiré révélerait aussi leur nombre. Seule exception :
    un parent défunt qui n'est cité nulle part ailleurs garde UN acte, vidé de ces informations.
    Un acte qui ne vient pas du GEDCOM peut citer n'importe qui dans son texte : il est écarté
    dès qu'il mentionne une personne retirée.
    """
    withheld = possibly_living(*_collect(acts), year=year)
    kept: List[Act] = []
    without_subject: List[Act] = []
    for act in acts:
        persons = [p for p in act.persons if _key(p) not in withheld]
        if len(persons) == len(act.persons):
            kept.append(act)
        elif persons and (act.source_type or "").startswith("GEDCOM"):
            remaining = act.model_copy(update={"persons": persons})
            if any((p.role or "").lower() not in _PARENT_ROLES for p in persons):
                kept.append(remaining)
            else:
                without_subject.append(remaining)

    mentioned = {_key(p) for act in kept for p in act.persons}
    for act in without_subject:
        keys = {_key(p) for p in act.persons}
        if not keys <= mentioned:
            kept.append(act.model_copy(update={"date": None, "location": None, "source_text": None}))
            mentioned |= keys

    logger.info(
        "Page publique : %d personne(s) peut-être en vie retirée(s), %d acte(s) sur %d conservés.",
        len(withheld),
        len(kept),
        len(acts),
    )
    return kept, withheld
