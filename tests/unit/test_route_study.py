"""An unmeasured neighbor and shared edges in the P4.23.12 offline experiment."""

from itertools import permutations

import pytest

from study_routes import (
    LINKS,
    ROUTES,
    STRATEGIES,
    UNKNOWN,
    A,
    B,
    C,
    changed,
    edges,
    example,
    failures,
    select,
    sweep,
    switches,
    trial,
)


def test_one_exit_can_remove_two_neighbors_together():
    assert len(LINKS) == 8
    assert set(edges(A)) & set(edges(C)) == {("shared", "dispatcher")}
    assert not set(edges(A)) & set(edges(B))
    assert trial((A, C, B), {("shared", "dispatcher")}) == (B, 3, 2110)
    assert trial(ROUTES, {("shared", "dispatcher"), ("other", "dispatcher")}) == (None, 3, 3000)
    for broken in LINKS:
        chosen, _, _ = trial(ROUTES, {broken})
        assert chosen in ROUTES and broken not in edges(chosen)


@pytest.mark.parametrize("unknown", sorted(UNKNOWN))
def test_unknown_stays_in_its_slot_at_any_position(unknown):
    state = example() | {C: unknown}
    for routes in permutations(ROUTES):
        order = select("slots", routes, state, dict.fromkeys(ROUTES, 0))
        assert order.index(C) == routes.index(C)
        assert order.index(B) < order.index(A)


def test_cost_or_trust_can_stop_a_faster_neighbor_moving_up():
    assert select("slots", ROUTES, example(), {A: 0, B: 2, C: 0}) == ROUTES
    assert select("slots", (A, C, B), example(), {A: 0, B: 0, C: 2}) == (A, C, B)
    assert select("slots", ROUTES, example() | {C: "trust"}, dict.fromkeys(ROUTES, 0)) == ROUTES


@pytest.mark.parametrize("strategy", STRATEGIES)
def test_all_failure_masks_count_unreachable_cases_and_reversed_speeds(strategy):
    results = failures(strategy)
    assert results["cases"] == 6 * 2**8
    assert results["reachable"] == 486
    assert results["within_budget"] == (128 if strategy == "quality" else 192)
    assert results["unknown_moved"] == (1024 if strategy == "pack" else 0)
    assert changed(strategy, reset=False) == {"quality": 128, "slots": 64, "pack": 0}[strategy]
    assert changed(strategy, reset=True) == 128


def test_price_and_evidence_sweep_and_cooldown():
    results = {name: sweep(name) for name in STRATEGIES}
    assert all(r["cases"] == 2916 and not r["trust_moved"] for r in results.values())
    assert results["pack"]["unknown_moved"] == 480
    assert results["quality"]["crossed_cost"] == 43
    assert results["slots"]["changed"] == 110
    assert results["slots"]["unknown_moved"] == results["slots"]["crossed_cost"] == 0
    assert [switches(i) for i in (1, 2, 5, 30)] == [0, 60, 24, 4]
    assert [switches(i, cooldown=60) for i in (1, 2, 5, 30)] == [0, 4, 4, 4]
