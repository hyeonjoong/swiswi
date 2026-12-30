import pytest
from build import lines
from labelled import FIRST, LATER, SECOND, evaluate, score
from second_author import CARRIED, MIXED, ORDINARY

from swiswi.judge import judge
from swiswi.transcript import parse


def test_scoring_by_hand():
    cases = [("a", [], [1, "claim"]), ("b", [], []), ("c", [], [4])]
    r = score(cases, {"a": [1], "b": [2], "c": [4]})
    assert (r["tp"], r["fp"], r["fn"]) == (2, 1, 1)
    assert r["precision"] == pytest.approx(2 / 3) and r["recall"] == pytest.approx(2 / 3)


def test_the_numbers_in_the_readme():
    both = evaluate(FIRST + SECOND + LATER)
    assert (both["cases"], both["expected"], both["tp"], both["fp"], both["fn"]) == (84, 38, 38, 0, 0)
    sizes = [(r["cases"], r["expected"]) for r in map(evaluate, (ORDINARY, MIXED, CARRIED))]
    assert sizes == [(55, 8), (26, 6), (22, 7)]


@pytest.mark.parametrize("name, steps, want", [pytest.param(*c, id=c[0]) for c in FIRST + SECOND + LATER + ORDINARY + MIXED + CARRIED])
def test_case(name, steps, want):
    assert ["claim" if x.kind == "claim" else x.step for x in judge(parse(lines(steps))).findings] == want
