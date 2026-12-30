package io.github.lujker.acpgw.radiostudy;

/** Two readings of the same battery in one process. No inference between endpoints. */
final class Interval {
    enum Source {
        BATTERY,
        EXTERNAL,
        UNKNOWN
    }

    enum Status {
        READY,
        OPEN,
        INVALID_TIME,
        EXTERNAL_POWER,
        UNKNOWN_POWER,
        NO_COUNTER,
        UNKNOWN_MODE,
        MODE_CHANGED,
        COUNTER_INCREASED,
        UNRESOLVED,
        MEASURED
    }

    static final class Reading {
        final long elapsedMs;
        final Long remainingNwh;
        final Source source;
        final Boolean saver;

        Reading(long elapsedMs, long energy, Source source, Boolean saver) {
            this.elapsedMs = elapsedMs;
            // A missing counter or an unusable, non-positive level is not zero consumption.
            this.remainingNwh = energy > 0 ? energy : null;
            this.source = source;
            this.saver = saver;
        }
    }

    final Reading initial;
    final Reading first;
    final Reading last;

    Interval(Reading now) {
        this(now, null, null);
    }

    private Interval(Reading initial, Reading first, Reading last) {
        this.initial = initial;
        this.first = first;
        this.last = last;
    }

    Interval record(Reading now) {
        if (first == null) return new Interval(initial, now, null);
        if (last == null) return new Interval(initial, first, now);
        return this;
    }

    Long durationMs() {
        if (last == null || first.elapsedMs < 0 || last.elapsedMs <= first.elapsedMs) return null;
        return last.elapsedMs - first.elapsedMs;
    }

    Status status() {
        if (first == null) return Status.READY;
        if (last == null) return Status.OPEN;
        if (durationMs() == null) return Status.INVALID_TIME;
        if (first.source == Source.EXTERNAL || last.source == Source.EXTERNAL)
            return Status.EXTERNAL_POWER;
        if (first.source != Source.BATTERY || last.source != Source.BATTERY)
            return Status.UNKNOWN_POWER;
        if (first.remainingNwh == null || last.remainingNwh == null) return Status.NO_COUNTER;
        if (first.saver == null || last.saver == null) return Status.UNKNOWN_MODE;
        if (!first.saver.equals(last.saver)) return Status.MODE_CHANGED;
        if (last.remainingNwh > first.remainingNwh) return Status.COUNTER_INCREASED;
        if (last.remainingNwh.equals(first.remainingNwh)) return Status.UNRESOLVED;
        return Status.MEASURED;
    }

    /** Selectable text for one manual paste. No wall time or device identity. */
    String meterLine() {
        Long change = usedNwh();
        if (change == null || durationMs() > 86_400_000L) return null;
        return "ACP-NWH1 "
                + first.remainingNwh
                + " "
                + last.remainingNwh
                + " "
                + durationMs()
                + " "
                + change
                + " "
                + (first.saver ? "1" : "0");
    }

    Long usedNwh() {
        return status() == Status.MEASURED ? first.remainingNwh - last.remainingNwh : null;
    }
}
