"""Personnes peut-être en vie : absentes de la page publique (AGENTS.md § 2.2).

Tous les noms et toutes les dates de ce fichier sont fictifs.
"""

import json

import pytest

from scripts import check_invariants
from src.core.models import Act, Person
from src.genealogy.privacy import Vital, latest_year, possibly_living, withhold_possibly_living

YEAR = 2026


def person(sid, role="principal", **fields):
    return Person(source_id=sid, first_name=f"P{sid}", last_name="VERGNE", role=role, **fields)


def act(*persons, source_type="GEDCOM_HEREDIS", **fields):
    fields.setdefault("source_text", "Filiation GEDCOM : texte de test")
    return Act(
        act_type="test", confidence_score=1.0, source_type=source_type, persons=list(persons), **fields
    )


def withheld(*acts):
    return withhold_possibly_living(list(acts), year=YEAR)[1]


@pytest.mark.parametrize(
    "date, expected",
    [
        ("21 FEB 1872", 1872),
        ("BET 1840 AND 1850", 1850),
        ("FROM 1840 TO 1850", 1850),
        ("BEF 1900", 1900),
        ("AFT 1850", None),
        ("FROM 1850", None),
        ("an IV", None),
        (None, None),
    ],
)
def test_annee_la_plus_tardive(date, expected):
    assert latest_year(date) == expected


@pytest.mark.parametrize(
    "fields, hidden",
    [
        ({"birth_date": "1980"}, True),
        ({"birth_date": "1906"}, True),
        ({"birth_date": "1905"}, False),
        ({"birth_date": "AFT 1850"}, True),
        ({"birth_date": "1980", "death_date": "2001"}, False),
        ({"birth_date": "1980", "death_place": "Aurillac"}, False),
        ({}, True),
    ],
)
def test_critere_sur_une_personne_seule(fields, hidden):
    assert withheld(act(person("@I1@", **fields))) == ({"@I1@"} if hidden else set())


def test_mere_sans_date_d_un_enfant_recent_est_retiree():
    """Le cas qu'un filtre sur la seule date de naissance laisse passer."""
    child = person("@I1@", "enfant", birth_date="1951", death_date="2000")
    assert withheld(act(child, person("@I2@", "mère"), date="1951")) == {"@I2@"}


def test_anciennete_prouvee_par_la_parente():
    """Un aïeul sans date reste publié si sa descendance prouve son époque, même de loin."""
    first = act(person("@I2@", "enfant"), person("@I3@", "père"))
    second = act(person("@I1@", "enfant", birth_date="1621"), person("@I2@", "père"), date="1621")
    third = act(person("@I4@", "enfant"), person("@I1@", "père", birth_date="1621"))
    assert withheld(first, second, third) == set()


def test_un_cycle_de_filiation_ne_bloque_pas_le_calcul():
    people = {"A": Vital(), "B": Vital(born_by=1700)}
    assert possibly_living(people, [("A", "B"), ("B", "A")], YEAR) == set()


def test_rien_de_la_personne_ne_subsiste():
    """Ni nom, ni date, ni lieu, ni texte, ni un acte vide par enfant retiré."""
    father = person("@I8@", "père", birth_date="1920", death_date="1999")
    children = [
        act(
            person(sid, "enfant", birth_date="3 MAR 1961", birth_place="Lieu-Secret"),
            father,
            date="3 MAR 1961",
            location="Lieu-Secret",
            source_text=f"Filiation GEDCOM : P{sid} VERGNE",
        )
        for sid in ("@I5@", "@I6@")
    ]
    kept, hidden = withhold_possibly_living(children, year=YEAR)
    assert hidden == {"@I5@", "@I6@"}
    dumped = " ".join(a.model_dump_json() for a in kept)
    assert not any(text in dumped for text in ("@I5@", "@I6@", "1961", "Lieu-Secret"))
    assert len(kept) == 1, "le père défunt garde un seul acte, quel que soit le nombre d'enfants"
    assert [p.source_id for p in kept[0].persons] == ["@I8@"]
    assert children[0].location == "Lieu-Secret", "la base locale ne doit pas être modifiée"


def test_un_acte_hors_gedcom_qui_cite_un_vivant_est_ecarte():
    old, recent = person("@I1@", birth_date="1800"), person("@I2@", "témoin", birth_date="1980")
    kept, _ = withhold_possibly_living([act(old, recent, source_type="GALLICA")], year=YEAR)
    assert kept == []


def _write_page(path, nodes, edges):
    path.write_text(
        f"        const NODES = {json.dumps(nodes)};\n        const EDGES = {json.dumps(edges)};\n",
        encoding="utf-8",
    )


def test_inv_10_detecte_une_personne_peut_etre_en_vie(monkeypatch, tmp_path):
    page = tmp_path / "index.html"
    monkeypatch.setattr(check_invariants, "PUBLIC_PAGE", page)
    old = {"id": "I1", "birth_date": "1801", "death_date": None}
    _write_page(page, [old], [])
    assert check_invariants.check_public_page_withholds_living() == []

    _write_page(page, [old, {"id": "I2", "birth_date": "1980", "death_date": None}], [])
    assert "I2" in check_invariants.check_public_page_withholds_living()[0].message

    page.write_text("page sans données", encoding="utf-8")
    assert "illisibles" in check_invariants.check_public_page_withholds_living()[0].message
