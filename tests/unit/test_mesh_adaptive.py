"""Adaptive order is a local hint, never a new route or permission."""

from itertools import permutations, product

import pytest

import study_routes as model
from acp_gateway.connectors.mesh_selection import AdaptiveOrder, Measurement, RouteOrder

A, B, C = ROUTES = model.ROUTES
NOW = model.NOW


def record(history, path, *results, at=NOW, passive=False):
    for i, result in enumerate(results):
        success = isinstance(result, int)
        kind = ("registered" if passive else "auth-required") if success else result
        sample = Measurement(at - len(results) + i + 1, kind, result if success else 1, None)
        history.record(path, sample, passive=passive)


def measured(passive=False):
    history = AdaptiveOrder()
    record(history, A, 700, 750, passive=passive)
    record(history, B, 110, 108, passive=passive)
    return history


def test_order_matches_exhaustive_offline_comparison():
    cases = 0
    for labels in product(model.TRIALS, repeat=3):
        state = dict(zip(ROUTES, labels, strict=True))
        for prices in ((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)):
            history = AdaptiveOrder()
            for path, label in state.items():
                for m in model.TRIALS[label]:
                    history.record(path, m)
            costs = dict(zip(ROUTES, prices, strict=True))
            decision = history.order(ROUTES, {k[1]: v for k, v in costs.items()}, NOW)
            assert decision.routes == model.select("slots", ROUTES, state, costs)
            cases += 1
    assert cases == 2916


@pytest.mark.parametrize("passive", [False, True])
def test_only_configured_paths_and_two_results_from_the_same_source(passive):
    history = measured(passive)
    record(history, ("pc", "stranger"), 1, 1, passive=passive)
    record(history, C, 2, 2, passive=not passive)
    for routes in permutations(ROUTES):
        fresh = measured(passive)
        record(fresh, C, 3, 3, passive=not passive)
        result = fresh.order(routes, {}, NOW)
        assert result.routes.index(C) == routes.index(C)
        assert result.routes.index(B) < result.routes.index(A)
    assert history.order(ROUTES, {}, NOW) == RouteOrder((B, A, C), "faster")
    record(history, A, 90, at=NOW + 1, passive=not passive)
    assert history.order(ROUTES, {}, NOW + 1).routes == ROUTES


@pytest.mark.parametrize(
    "bad",
    [
        "certificate",
        "relay-denied",
        "wrong-path",
        "tls",
        "unexpected-accept",
        "wrong-response",
        "unknown",
    ],
)
def test_one_live_trust_or_protocol_failure_freezes_all_comparisons(bad):
    history = measured(passive=True)
    record(history, C, bad)
    assert history.order(ROUTES, {}, NOW) == RouteOrder(ROUTES, "unverified")
    record(history, C, 120, 125, at=NOW + 2, passive=True)
    assert history.order(ROUTES, {}, NOW + 2).reason == "unverified"


def test_unsupported_automatic_check_does_not_replace_passive_lan_observations():
    history = measured(passive=True)
    record(history, B, "probe-unsupported", "probe-unsupported", at=NOW + 5)
    assert history.order(ROUTES, {}, NOW + 5) == RouteOrder((B, A, C), "faster")


def test_two_consistent_pre_registration_failures_only_and_matching_observations():
    history = AdaptiveOrder()
    record(history, A, "peer-down", 100, passive=True)
    record(history, B, 230, 200, passive=True)
    assert history.order((A, B), {}, NOW) == RouteOrder((A, B), "unstable")
    record(history, A, "peer-down", "timeout", at=NOW + 2, passive=True)
    assert history.order((A, B), {}, NOW + 2) == RouteOrder((B, A), "available")
    history.clear()
    record(history, A, 90, passive=True, at=NOW + 3)
    record(history, B, 700, 110, passive=True, at=NOW + 3)
    assert history.order((A, B), {}, NOW + 3) == RouteOrder((A, B), "pending")


def test_source_cost_and_combined_reasons_across_independent_blocks():
    history = measured()
    d = ("pc", "d")
    record(history, C, "timeout", "exit-down", passive=True)
    record(history, d, 401, 415, passive=True)
    assert history.order((*ROUTES, d), {"c": 1, "d": 1}, NOW) == RouteOrder((B, A, d, C), "mixed")
    assert history.order((C, A, B, d), {"b": 1, "d": 1}, NOW + 60).routes == (C, A, B, d)
    assert history.order((A, C, B), {"c": 1}, NOW + 61).routes == (A, C, B)


def test_promotion_cooldown_does_not_keep_stale_evidence_in_use():
    history = measured()
    assert history.order(ROUTES, {}, NOW).routes == (B, A, C)
    assert history.order(ROUTES, {}, NOW + 1).routes == (B, A, C)
    history.clear()
    assert history.order(ROUTES, {}, NOW + 2).routes == ROUTES
    for path, ms in [(A, 800), (B, 100)]:
        record(history, path, ms, ms, at=NOW + 4)
    assert history.order(ROUTES, {}, NOW + 59).routes == ROUTES
    assert history.order(ROUTES, {}, NOW + 60).routes == (B, A, C)
    assert history.order(ROUTES, {}, NOW + 903).routes == ROUTES


@pytest.mark.parametrize("at", [NOW - 899, NOW + 1, float("nan"), float("inf")])
def test_evidence_from_the_future_or_past_cannot_promote(at):
    history = measured()
    record(history, B, 20, 20, at=at)
    assert history.order(ROUTES, {}, NOW).routes == ROUTES


def test_no_churn_on_jitter_or_short_bursts():
    for period, changes in [(1, 0), (2, 4), (30, 4)]:
        history = AdaptiveOrder()
        order = ROUTES
        count = 0
        for now in range(120):
            a, b = (700, 110) if now // period % 2 == 0 else (110, 700)
            for path, ms in ((A, a), (B, b), (C, 800)):
                record(history, path, ms, passive=True, at=now)
            chosen = history.order(ROUTES, {}, now).routes
            count += chosen != order
            order = chosen
        assert count == changes


def test_unsupported_probes_and_a_link_reset_cannot_erase_a_recent_refusal():
    history = measured(passive=True)
    record(history, B, "certificate", at=NOW + 1)
    record(history, B, "probe-unsupported", "probe-unsupported", at=NOW + 3)
    assert history.order(ROUTES, {}, NOW + 3) == RouteOrder(ROUTES, "unverified")
    history.clear()
    record(history, A, 700, 701, at=NOW + 899, passive=True)
    record(history, B, 110, 108, at=NOW + 899, passive=True)
    assert history.order(ROUTES, {}, NOW + 900) == RouteOrder(ROUTES, "unverified")
    assert history.order(ROUTES, {}, NOW + 901) == RouteOrder((B, A, C), "faster")


@pytest.mark.parametrize("ms", [-1, 0, 60001, True, 0.5, float("nan"), float("inf")])
def test_bad_duration_cannot_promote_a_faster_or_demote_a_slower_path(ms):
    for path in (A, B):
        history = measured()
        for stamp in [NOW + 1, NOW + 2]:
            history.record(path, Measurement(stamp, "auth-required", ms, None))
        assert history.order(ROUTES, {}, NOW + 2).routes == ROUTES
