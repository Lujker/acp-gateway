from itertools import product
from pathlib import Path

import pytest

import record_radio
import report_radio
import study_radio as lab


def loopback_study():
    sample = lab.separate_clocks()
    sample.update(evidence="jvm-loopback", link="lan", role="client", lan="shared")
    sample["meters"].update(phone="unknown", peer="unknown")
    sample["plan"].update(phone_mw=None, peer_mw=None, bytes_per_second=None)
    for row in sample["runs"]:
        for phase in ("idle", "trial"):
            row[phase].update(phone=None, peer=None)
            row[phase]["meter_ms"].update(phone=None, peer=None)
    return sample


@pytest.mark.parametrize(
    ("lang", "label", "client"),
    [("en", "JVM loopback", "JVM client"), ("ru", "Локальный стенд JVM", "Клиент JVM")],
)
def test_jvm_source_reports_unavailable_energy_and_identifies_the_client(lang, label, client):
    data = loopback_study()
    result = lab.analyze(data)
    assert result["status"] == "incomplete"
    html = report_radio.Report(data, lang).page("")
    assert label in html and f"<h1>{client}" in html
    assert "<h1>Android" not in html
    assert "jvm-loopback" in record_radio.render(data, lang=lang)
    for name in ("phone_mw", "peer_mw"):
        assert all(r["rates"][name]["added"] is None for r in result["runs"])


def test_loopback_cannot_claim_physical_roles_energy_or_traffic_measurement():
    trial = loopback_study()
    for pair, state, lan, meter, link in product(
        ("android-android", "android-linux", "android-windows"),
        ("foreground", "permission-denied", "doze"),
        ("shared", "absent"),
        ("unknown", "remaining-mWh"),
        ("lan", "ble"),
    ):
        trial.update(
            pair=pair,
            state=state,
            lan=lan,
            link=link,
            role="client" if link == "lan" else "central-client",
        )
        trial["meters"]["phone"] = meter
        expected = (
            pair != "android-android"
            and state == "foreground"
            and lan == "shared"
            and meter == "unknown"
            and link == "lan"
        )
        if expected:
            assert lab.analyze(trial)["status"] == "incomplete"
        else:
            with pytest.raises(lab.InvalidStudy):
                lab.analyze(trial)
    data = loopback_study()
    data["meters"]["traffic"] = "interface"
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(data)


@pytest.fixture
def bench(monkeypatch):
    folder = Path(__file__).resolve().parents[2] / "clients/android-lan"
    monkeypatch.syspath_prepend(str(folder))
    import study_lan

    return study_lan


@pytest.mark.parametrize(
    ("case", "sizes", "frames", "times", "volume"),
    [
        ("read", (1, 1), [16, 49, 115], [5, 30, 110], 284),
        ("second-query", (2, 1), [16, 49, 115], [203, 246, 318], 336),
        ("no-discovery", (2, 0), [], [], 104),
        ("before-tls", (1, 1), [], [1], 104),
        ("no-reply", (1, 1), [16, 49], [2, 46], 169),
        ("same-id", (1, 1), [16, 49, 115], [0, 2, 2000], 284),
    ],
)
def test_loopback_counts_only_transferred_payload_and_truncates_at_the_window_boundary(
    bench, case, sizes, frames, times, volume
):
    capture = bench.Observation(case)
    capture.incoming = [52] * sizes[0]
    capture.outgoing = [52] * sizes[1]
    capture.frames = frames.copy()
    capture.discarded = int(case == "no-reply")
    capture.stages = times.copy()
    assert capture.verify(2000) == [x for x in times if x < 2000]
    assert capture.volume == volume
    capture.incoming.append(52)
    with pytest.raises(AssertionError):
        capture.verify(2000)
    capture.incoming.pop()
    capture.frames.append(1)
    with pytest.raises(AssertionError):
        capture.verify(2000)


def test_trials_never_describe_a_real_radio_or_battery(bench):
    trial = bench.series(1000)
    report = lab.analyze(trial)
    assert report["planned"] == 12 and not report["observed"]
    assert report["evidence"] == "jvm-loopback" and report["link"] == "lan"
    assert report["meters"] == {"phone": "unknown", "peer": "unknown", "traffic": "app"}


@pytest.mark.asyncio
async def test_window_does_not_finish_early_with_coarse_event_loop_clock(bench, monkeypatch):
    stamps = iter((0, 990_000_000, 999_998_199, 1_000_024_095))
    waits = []

    async def delay(period):
        waits.append(period)

    monkeypatch.setattr(bench, "perf_counter_ns", lambda: next(stamps))
    monkeypatch.setattr(bench.asyncio, "sleep", delay)
    await bench._until(1_000_000_000)
    assert waits == [1.0, 0.01, 0.001]


@pytest.mark.parametrize(
    ("case", "queries", "steps", "received", "client"),
    [
        ("read", 1, 3, "1 0 2 110 101 183", [0, 2, 110]),
        ("second-query", 2, 3, "2 203 205 280 153 183", [203, 205, 280]),
        ("no-discovery", 2, 0, "2 -1 -1 -1 104 0", []),
        ("before-tls", 1, 1, "1 0 -1 -1 52 52", [0]),
        ("no-reply", 1, 2, "1 2 15 -1 101 68", [2, 15]),
        ("same-id", 1, 3, "1 0 0 0 101 183", [0, 0, 0]),
    ],
)
def test_client_observes_the_same_attempt_from_its_own_clock(
    bench, case, queries, steps, received, client
):
    capture = bench.Observation(case)
    capture.incoming = [52] * queries
    capture.stages = [1, 2, 3][:steps]
    capture.outgoing = [52] if steps else []
    capture.frames = [16, 49, 115] if steps == 3 else [16, 49] if steps == 2 else []
    clock, sent, read = capture.client(received)
    assert clock == client and sent + read == capture.volume
    capture.incoming.append(52)
    with pytest.raises(AssertionError):
        capture.client(received)


@pytest.mark.parametrize(
    "reply",
    ["none", "1 4", "1 9 2 3", "1 0 10 14000", "1 0 3 8", "1 2 -1 4", "1 -1 -1 -1", "1 0 3 -2"],
)
def test_unknown_or_impossible_client_timing_is_not_a_measured_window(bench, reply):
    capture = bench.Observation(
        "no-reply", stages=[1, 2], incoming=[52], outgoing=[52], frames=[16, 49]
    )
    with pytest.raises(AssertionError):
        capture.client(reply + " 101 68")


@pytest.mark.parametrize(
    "counts", ["", "101", "-1 -1", "68 101", "100 69", "101 183", "101 0", "101 68 0"]
)
def test_byte_totals_need_both_directions_even_after_a_lost_reply(bench, counts):
    capture = bench.Observation(
        "no-reply", stages=[1, 2], incoming=[52], outgoing=[52], frames=[16, 49]
    )
    with pytest.raises(AssertionError):
        capture.client("1 0 3 -1 " + counts)
