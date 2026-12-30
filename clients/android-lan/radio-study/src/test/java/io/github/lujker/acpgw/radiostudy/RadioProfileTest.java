package io.github.lujker.acpgw.radiostudy;

import static org.junit.Assert.*;

import io.github.lujker.acpgw.radiostudy.RadioProfile.Power;

import org.junit.Test;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.function.Consumer;

public final class RadioProfileTest {
    private static RadioProfile make(int api, Boolean le, RadioProfile.Adapter adapter) {
        return new RadioProfile(api, true, le, null, false, () -> adapter);
    }

    private static final class Fake implements RadioProfile.Adapter {
        Power end = Power.ON;
        int reads;
        boolean denied;

        @Override
        public Power state() {
            if (++reads == 1) return Power.ON;
            if (denied) throw new SecurityException();
            return end;
        }

        @Override
        public boolean multiple() {
            throw new UnsupportedOperationException();
        }

        @Override
        public boolean extended() {
            return true;
        }
    }

    @Test
    public void olderApisAndUndeclaredBleNeverReadTheAdapter() {
        for (int api : new int[] {29, 30, 31, 37}) {
            for (Boolean le : new Boolean[] {null, false, true}) {
                if (api >= 31 && Boolean.TRUE.equals(le)) continue;
                RadioProfile info =
                        new RadioProfile(
                                api,
                                null,
                                le,
                                true,
                                false,
                                () -> {
                                    throw new AssertionError("unexpected adapter access");
                                });
                assertEquals(Power.UNKNOWN, info.power);
                assertNull(info.multiple);
                assertNull(info.extended);
            }
        }
        assertEquals(
                "ACP-RADIO1 29 yes yes unknown no unknown unknown unknown",
                make(29, true, null).line());
    }

    @Test
    public void aMissingAdapterOrBlockedServiceCannotBecomePoweredOff() {
        RadioProfile missing = make(37, true, null);
        RadioProfile denied =
                new RadioProfile(
                        37,
                        true,
                        true,
                        null,
                        false,
                        () -> {
                            throw new SecurityException("PRIVATE");
                        });
        assertEquals("ACP-RADIO1 37 yes yes unknown no unknown unknown unknown", missing.line());
        assertEquals(missing.line(), denied.line());
    }

    @Test
    public void retainIndependentAnswersOnlyWhenPowerIsStable() {
        Fake adapter = new Fake();
        assertEquals(
                "ACP-RADIO1 31 yes yes unknown no on unknown yes", make(31, true, adapter).line());
        assertEquals(2, adapter.reads);
        for (Power state : new Power[] {Power.CHANGING, Power.OFF, Power.UNKNOWN}) {
            adapter = new Fake();
            adapter.end = state;
            RadioProfile info = make(37, true, adapter);
            assertEquals(state == Power.UNKNOWN ? Power.UNKNOWN : Power.CHANGING, info.power);
            assertNull(info.multiple);
            assertNull(info.extended);
        }
        adapter = new Fake();
        adapter.denied = true;
        assertEquals(Power.UNKNOWN, make(37, true, adapter).power);
    }

    @Test
    public void noCapabilityQueriesWhenOffOrChanging() {
        for (Power before : new Power[] {Power.OFF, Power.CHANGING, Power.UNKNOWN}) {
            RadioProfile.Adapter adapter =
                    new RadioProfile.Adapter() {
                        public Power state() {
                            return before;
                        }

                        public boolean multiple() {
                            throw new AssertionError();
                        }

                        public boolean extended() {
                            throw new AssertionError();
                        }
                    };
            RadioProfile info = make(37, true, adapter);
            assertEquals(before, info.power);
            assertNull(info.extended);
            assertNull(info.multiple);
        }
    }

    @Test
    public void pauseBeforeOrAfterReadForgetsOnlyItsOwnReceiver() {
        for (boolean late : new boolean[] {false, true}) {
            RadioProbe probe = new RadioProbe();
            ArrayDeque<Runnable> worker = new ArrayDeque<>(), ui = new ArrayDeque<>();
            List<RadioProfile> visible = new ArrayList<>();
            Consumer<RadioProfile> first = visible::add, next = visible::add;
            RadioProfile row = make(37, true, new Fake());
            assertTrue(probe.start(worker::add, ui::add, () -> row, first));
            if (late) worker.remove().run();
            probe.forget(first);
            assertFalse(probe.start(worker::add, ui::add, () -> row, next));
            if (!late) worker.remove().run();
            ui.remove().run();
            assertTrue(visible.isEmpty());
            assertTrue(probe.start(worker::add, ui::add, () -> row, next));
            probe.forget(first);
            worker.remove().run();
            assertTrue(visible.isEmpty());
            ui.remove().run();
            assertEquals(List.of(row), visible);
        }
    }

    @Test
    public void unavailableWorkerAndReadFailureDoNotLeaveAStuckPanel() {
        RadioProbe probe = new RadioProbe();
        List<RadioProfile> visible = new ArrayList<>();
        RadioProfile row = make(37, true, null);
        assertFalse(
                probe.start(
                        work -> {
                            throw new IllegalStateException();
                        },
                        Runnable::run,
                        () -> row,
                        visible::add));
        assertTrue(
                probe.start(
                        Runnable::run,
                        Runnable::run,
                        () -> {
                            throw new SecurityException();
                        },
                        visible::add));
        assertTrue(probe.start(Runnable::run, Runnable::run, () -> row, visible::add));
        assertEquals(2, visible.size());
        assertNull(visible.get(0));
        assertSame(row, visible.get(1));
    }
}
