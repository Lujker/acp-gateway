package io.github.lujker.acpgw.radiostudy;

import static org.junit.Assert.*;

import io.github.lujker.acpgw.radiostudy.Interval.Reading;
import io.github.lujker.acpgw.radiostudy.Interval.Source;
import io.github.lujker.acpgw.radiostudy.Interval.Status;

import org.junit.Test;

public final class IntervalTest {
    private static Reading normal(long elapsed, long energy) {
        return new Reading(elapsed, energy, Source.BATTERY, false);
    }

    private static final Reading A = normal(20, 25_000_000_000L);
    private static final Reading B = normal(120_020, 24_900_000_000L);
    private static final Interval READY = new Interval(normal(10, 30_000_000_000L));

    @Test
    public void beginUsesFreshReadingAndDoesNotCompareToPreview() {
        assertEquals(Status.READY, READY.status());
        assertNull(READY.durationMs());
        assertNull(READY.usedNwh());
        Interval pending = READY.record(A);
        assertEquals(Status.OPEN, pending.status());
        assertNull(pending.durationMs());
        assertNull(pending.usedNwh());
        Interval done = pending.record(B);
        assertEquals(Status.MEASURED, done.status());
        assertEquals(Long.valueOf(120_000L), done.durationMs());
        assertEquals(Long.valueOf(100_000_000L), done.usedNwh());
        assertSame(done, done.record(normal(140_020, 20)));
        assertSame(A, done.first);
        assertSame(B, done.last);
        assertNull(READY.first);
    }

    private static void invalid(Reading a, Reading b, Status status) {
        Interval run = READY.record(a).record(b);
        assertEquals(status, run.status());
        assertNull(run.usedNwh());
        assertNull(run.meterLine());
        if (status == Status.INVALID_TIME) assertNull(run.durationMs());
        else assertNotNull(run.durationMs());
    }

    @Test
    public void invalidTimeAndExtremeReadings() {
        invalid(A, A, Status.INVALID_TIME);
        invalid(B, A, Status.INVALID_TIME);
        invalid(normal(Long.MIN_VALUE, 200), normal(Long.MAX_VALUE, 100), Status.INVALID_TIME);
        Interval run = READY.record(normal(0, Long.MAX_VALUE)).record(normal(Long.MAX_VALUE, 1));
        assertEquals(Long.valueOf(Long.MAX_VALUE), run.durationMs());
        assertEquals(Long.valueOf(Long.MAX_VALUE - 1), run.usedNwh());
        assertNull(run.meterLine());
    }

    @Test
    public void meterLineOnlyUsesCompletedIntervalsWithinOneDay() {
        assertNull(READY.meterLine());
        assertNull(READY.record(A).meterLine());
        Interval s = READY.record(new Reading(20, Long.MAX_VALUE, Source.BATTERY, true));
        assertEquals(
                "ACP-NWH1 9223372036854775807 1 86400000 9223372036854775806 1",
                s.record(new Reading(86_400_020L, 1, Source.BATTERY, true)).meterLine());
        assertNull(s.record(new Reading(86_400_021L, 1, Source.BATTERY, true)).meterLine());
        assertEquals(
                "ACP-NWH1 2 1 1 1 0", READY.record(normal(1, 2)).record(normal(2, 1)).meterLine());
    }

    @Test
    public void plateauIsNotZeroAndGainsAreNotConsumption() {
        invalid(A, normal(21, 25_000_000_000L), Status.UNRESOLVED);
        invalid(A, normal(21, 25_000_000_001L), Status.COUNTER_INCREASED);
        for (long missing : new long[] {Long.MIN_VALUE, -1, 0}) {
            invalid(A, normal(21, missing), Status.NO_COUNTER);
            invalid(normal(1, missing), B, Status.NO_COUNTER);
        }
    }

    @Test
    public void powerAndSaverAreCheckedAtBothEnds() {
        for (Source s : new Source[] {Source.EXTERNAL, Source.UNKNOWN}) {
            Status result = s == Source.EXTERNAL ? Status.EXTERNAL_POWER : Status.UNKNOWN_POWER;
            invalid(new Reading(20, 25_000_000_000L, s, false), B, result);
            invalid(A, new Reading(30, 200, s, false), result);
        }
        for (Boolean mode : new Boolean[] {true, null}) {
            Status result = mode == null ? Status.UNKNOWN_MODE : Status.MODE_CHANGED;
            invalid(new Reading(20, 25_000_000_000L, Source.BATTERY, mode), B, result);
            invalid(A, new Reading(30, 200, Source.BATTERY, mode), result);
        }
    }

    @Test
    public void combinationsWithUncertainEndpointsNeverPublishAValue() {
        Boolean[] modes = {true, false, null};
        long[] energy = {-1, 33, 35};
        int total = 0, measured = 0;
        for (Source s : Source.values())
            for (Source t : Source.values())
                for (Boolean m : modes)
                    for (Boolean n : modes)
                        for (long a : energy)
                            for (long b : energy) {
                                Interval run =
                                        READY.record(new Reading(1, a, s, m))
                                                .record(new Reading(10, b, t, n));
                                boolean valid =
                                        s == Source.BATTERY
                                                && s == t
                                                && m != null
                                                && m.equals(n)
                                                && a > b
                                                && b > 0;
                                assertEquals(valid, run.usedNwh() != null);
                                assertEquals(valid, run.meterLine() != null);
                                assertEquals(valid, run.status() == Status.MEASURED);
                                if (valid) measured++;
                                total++;
                            }
        assertEquals(729, total);
        assertEquals(2, measured);
    }
}
