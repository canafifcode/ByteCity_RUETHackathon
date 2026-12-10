"""Stress test: perturb supported sentences. The parser may decline (the LLM then reads it) but must never
return a meaning the edited text does not have."""
import random
import re

from app.parser import parse_rule
from test_parser_fuzz import LEAVES

OUT = "then decline it as an account takeover, and don't check any further rules."


def cond(text):
    got = parse_rule(f"If {text}, {OUT}")
    return None if got is None else got["when"]


def upper_outside_quotes(t):
    return re.sub(r'"[^"]*"|[^"]+', lambda m: m.group(0) if m.group(0).startswith('"') else m.group(0).upper(), t)


def test_harmless_formatting_changes_never_change_the_result():
    for text, want in LEAVES:
        for mutate in (upper_outside_quotes, lambda t: t.replace("'", "\u2019"), lambda t: t.replace(" ", "  "),
                       lambda t: t.replace(" ", "\n", 3)):
            assert cond(mutate(text)) == want, mutate(text)


SYNONYMS = [("made", "performed"), ("has already", "already has"), ("before this one", "prior to this one"), ("minutes", "mins"),
            ("customer", "client"), ("payee", "beneficiary"), ("card payments", "card transactions"), ("at least", "a minimum of"),
            ("or more", "or above"), ("or less", "or below"), ("sent", "transmitted"), ("elderly", "senior"), ("latest", "most recent")]


def test_unknown_synonyms_are_declined_or_read_the_same():
    for text, want in LEAVES:
        for a, b in SYNONYMS:
            if a in text:
                assert cond(text.replace(a, b, 1)) in (None, want), (a, b, text)


FLIPS = [("or more", "or less"), ("or less", "or more"), ("at least", "no more than"), ("more than", "less than"),
         ("less than", "more than"), ("never paid", "paid"), ("one of", "none of"), ("elderly", "student"), ("RTGS", "NPSB")]


def test_meaning_flips_are_never_read_as_the_original():
    for text, want in LEAVES:
        for a, b in FLIPS:
            if a in text:
                assert cond(text.replace(a, b, 1)) != want, (a, b, text)


NEGATIONS = [("is", "is not"), ("has", "has not"), ("was", "was not"), ("made", "never made"), ("sent", "did not send")]


def test_inserted_negations_are_never_read_as_the_original():
    for text, want in LEAVES:
        for a, b in NEGATIONS:
            if a in text:
                assert cond(text.replace(a, b, 1)) != want, (a, b, text)


def test_wrong_units_are_declined():
    for text, _ in LEAVES:
        for a, b in [("minutes", "hours"), ("minutes", "seconds"), ("days", "weeks")]:
            if a in text:
                assert cond(text.replace(a, b, 1)) is None, (a, b, text)


def test_random_word_edits_only_change_the_result_by_editing_a_list():
    rng = random.Random(5)
    for text, want in LEAVES:
        words = text.split(" ")
        for _ in range(80):
            v = list(words)
            i = rng.randrange(len(v))
            kind = rng.choice(["del", "dup", "swap"])
            if kind == "del":
                del v[i]
            elif kind == "dup":
                v.insert(i, v[i])
            elif i + 1 < len(v):
                v[i], v[i + 1] = v[i + 1], v[i]
            edited = " ".join(v)
            got = cond(edited)
            if got is None or got == want:
                continue
            # the only legitimate difference: the edit changed the contents of a list the sentence spells out
            assert got["op"] in ("in", "not_in", "contains_any") and got["fact"] == want["fact"], (edited, got)
