"""Offline route-order experiment for P4.23.12.

The trial begins after the direct path fails. A and C share the last exit.
Measurements describe the previous contact. Every subset of the eight
remaining links is tried, with no probabilities assigned to failures.
"""

from collections import Counter
from itertools import chain, permutations, product

from acp_gateway.connectors.mesh_selection import Measurement, choose

A = ("pc", "a", "shared")
B = ("pc", "b", "other")
C = ("pc", "c", "shared")
ROUTES = (A, B, C)
DELAYS = {A: 700, B: 110, C: 40}
STRATEGIES = ("quality", "pack", "slots")
NOW = 1000
DEADLINE = 500
FAILURE = 1000


def edges(path):
    return tuple(zip(path, (*path[1:], "dispatcher"), strict=True))


LINKS = tuple(dict.fromkeys(chain.from_iterable(map(edges, ROUTES))))


def pair(ms, result="auth-required", *, end=NOW):
    return tuple(Measurement(end - age, result, ms, None) for age in (60, 0))


TRIALS = {
    "slow": pair(700),
    "fast": pair(110),
    "down": pair(1000, "peer-down"),
    "absent": (),
    "single": pair(40)[1:],
    "old": pair(40, end=160),
    "mixed": (pair(40)[0], pair(1000, "timeout")[1]),
    "unsupported": pair(2, "probe-unsupported"),
    "trust": pair(2, "certificate")[1:],
}
UNKNOWN = {"absent", "single", "old", "mixed", "unsupported"}


def select(strategy, routes, state, costs):
    """Keep cost boundaries and use the production margins on comparable pairs."""
    data = {path: TRIALS[state[path]] for path in routes}
    if strategy == "quality":
        return choose(routes, data, NOW).routes
    if "trust" in state.values():
        return routes
    result = list(routes)
    start = 0
    while start < len(routes):
        end = start + 1
        while end < len(routes) and costs[routes[end]] == costs[routes[start]]:
            end += 1
        block = routes[start:end]
        known = tuple(path for path in block if state[path] not in UNKNOWN)
        ordered = choose(known, data, NOW).routes
        if strategy == "pack":
            result[start:end] = [*ordered, *(path for path in block if path not in known)]
        elif strategy == "slots":
            ranked = iter(ordered)
            result[start:end] = [next(ranked) if path in known else path for path in block]
        else:
            raise ValueError(strategy)
        start = end
    return tuple(result)


def example():
    return {A: "slow", B: "fast", C: "absent"}


def trial(routes, failed, delays=DELAYS):
    """All reachable paths succeed. A failed path consumes a fixed budget."""
    elapsed = 0
    for attempt, path in enumerate(routes, 1):
        if failed.isdisjoint(edges(path)):
            return path, attempt, elapsed + delays[path]
        elapsed += FAILURE
    return None, len(routes), elapsed


def failures(strategy, *, delays=DELAYS, reset=False):
    totals = Counter()
    state = dict.fromkeys(ROUTES, "absent") if reset else example()
    for routes in permutations(ROUTES):
        order = select(strategy, routes, state, dict.fromkeys(ROUTES, 0))
        for bits in product((False, True), repeat=len(LINKS)):
            failed = {link for link, lost in zip(LINKS, bits, strict=True) if lost}
            path, attempts, elapsed = trial(order, failed, delays)
            totals["cases"] += 1
            totals["tried"] += attempts
            totals["reachable"] += path is not None
            totals["within_budget"] += path is not None and elapsed <= DEADLINE
            totals["unknown_moved"] += order.index(C) != routes.index(C)
            totals["spent_ms"] += elapsed
    return dict(totals)


def changed(strategy, *, reset):
    """The two measured links exchanged speeds at the most recent address change."""
    return failures(strategy, delays={A: 110, B: 700, C: 40}, reset=reset)["within_budget"]


def sweep(strategy):
    """Cost shapes cover no boundary, both one-sided cuts and a middle island."""
    totals = Counter()
    for labels in product(TRIALS, repeat=3):
        state = dict(zip(ROUTES, labels, strict=True))
        for prices in ((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)):
            costs = dict(zip(ROUTES, prices, strict=True))
            order = select(strategy, ROUTES, state, costs)
            if len(order) != len(ROUTES) or set(order) != set(ROUTES):
                raise RuntimeError("route lost or added")
            totals["cases"] += 1
            totals["changed"] += order != ROUTES
            totals["trust_moved"] += "trust" in labels and order != ROUTES
            totals["unknown_moved"] += any(
                state[path] in UNKNOWN and path != order[i] for i, path in enumerate(ROUTES)
            )
            totals["crossed_cost"] += any(
                set(order[:i]) != set(ROUTES[:i]) for i in (1, 2) if prices[i] != prices[i - 1]
            )
    return dict(totals)


def switches(period, *, count=120, cooldown=0):
    """Count order changes with synthetic evidence arriving every second."""
    history = {}
    last = ROUTES
    last_change = -cooldown
    total = 0
    for step in range(count):
        a, b = (700, 110) if (step // period) % 2 == 0 else (110, 700)
        for path, ms in zip(ROUTES, (a, b, 800), strict=True):
            record = Measurement(step, "auth-required", ms, None)
            history[path] = (*history.get(path, ())[-1:], record)
        decision = choose(ROUTES, history, step).routes
        # Always allow return to configured order. Limit only new promotions.
        if decision != last and decision != ROUTES:
            if step - last_change < cooldown:
                continue
            last_change = step
        total += decision != last
        last = decision
    return total


def main():
    for name in STRATEGIES:
        print(name, "failures", failures(name))
        print(name, "evidence", sweep(name))
        print(name, "reversed, before/after reset", [changed(name, reset=x) for x in (False, True)])
    for period in (1, 2, 5, 30):
        print("flips every", period, "samples", [switches(period, cooldown=c) for c in (0, 60)])


if __name__ == "__main__":
    main()
