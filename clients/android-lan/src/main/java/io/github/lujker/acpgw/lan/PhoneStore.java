package io.github.lujker.acpgw.lan;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.security.GeneralSecurityException;
import java.security.KeyPair;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.Locale;

import javax.crypto.SecretKey;

/**
 * One app-private journal. Use a single instance in the app process, on a worker thread. Operations
 * require the exact screen the user saw. A failure during a write invalidates that screen until a
 * fresh open verifies the durable record.
 */
final class PhoneStore {
    static final int MAX_FILE = 12 * 1024;

    interface Keys {
        boolean empty() throws GeneralSecurityException;

        KeyPair signing(boolean create) throws GeneralSecurityException;

        SecretKey storage(boolean create) throws GeneralSecurityException;

        SecretKey discovery() throws GeneralSecurityException;

        void install(SecretKey secret) throws GeneralSecurityException;

        void erase() throws GeneralSecurityException;
    }

    interface Journal {
        /** Null only if absent. Implementations must enforce MAX_FILE before allocating. */
        byte[] read() throws IOException;

        void write(byte[] record) throws IOException;

        void delete() throws IOException;
    }

    static final class Computer {
        final String name;
        final Ipv4Lan lan;
        final int port;
        final LanPair pair;

        Computer(ClientIdentity self, String name, Ipv4Lan lan, int port, LanPair pair)
                throws IOException {
            validate(self, name, lan, port);
            require(pair != null && pair.belongsTo(self));
            this.name = name;
            this.lan = lan;
            this.port = port;
            this.pair = pair;
        }

        static void validate(ClientIdentity self, String name, Ipv4Lan lan, int port)
                throws IOException {
            require(
                    ClientIdentity.validName(name)
                            && !self.name.equals(name)
                            && lan != null
                            && port >= 1024
                            && port <= 65535);
        }
    }

    static final class Profile {
        final ClientIdentity self;
        final Computer pc;
        final ReportData last;
        final long checkedMillis;
        final boolean needsCheck;

        Profile(ClientIdentity self, Computer pc, ReportData last, long checked, boolean needsCheck)
                throws IOException {
            require(
                    last == null
                            ? checked == 0 && !needsCheck
                            : pc != null && checked > 0 && checked < ReportData.YEAR_10000 * 1000);
            this.self = self;
            this.pc = pc;
            this.last = last;
            this.checkedMillis = checked;
            this.needsCheck = needsCheck;
        }

        long age(long wallMillis) {
            if (last == null
                    || wallMillis < checkedMillis
                    || wallMillis >= ReportData.YEAR_10000 * 1000) return -1;
            return (wallMillis - checkedMillis) / 1000;
        }

        boolean mayRead(String task) {
            return pc != null && Report.validId(task) && (!needsCheck || last.task.equals(task));
        }
    }

    private final Keys keys;
    private final Journal file;

    static final class Erase {
        private Erase() {}
    }

    private boolean opened;
    private boolean failedOpen;
    private Erase pendingErase;
    private Profile current;

    PhoneStore(Keys keys, Journal file) {
        this.keys = keys;
        this.file = file;
    }

    private void invalidate() {
        opened = false;
        current = null;
        failedOpen = false;
        pendingErase = null;
    }

    synchronized Profile open() throws IOException {
        invalidate();
        try {
            byte[] data = file.read();
            if (data == null) require(keys.empty());
            else current = PhoneRecord.open(keys, data);
            opened = true;
            return current;
        } catch (GeneralSecurityException | RuntimeException error) {
            throw new IOException("Cannot verify this phone profile", error);
        } finally {
            failedOpen = !opened;
        }
    }

    synchronized Profile create() throws IOException {
        require(opened && current == null);
        invalidate();
        try {
            require(file.read() == null && keys.empty());
            long id = new SecureRandom().nextLong() & 0xffffffffffffL;
            String name = String.format(Locale.ROOT, "phone_%012x", id);
            ClientIdentity self =
                    ClientIdentity.create(name, keys.signing(true), System.currentTimeMillis());
            keys.storage(true);
            return commit(new Profile(self, null, null, 0, false));
        } catch (GeneralSecurityException | RuntimeException error) {
            throw new IOException("Cannot create the phone identity", error);
        }
    }

    synchronized Profile pair(
            Profile screen, PairOffer offer, String name, Ipv4Lan lan, int port, String suffix)
            throws IOException {
        check(screen);
        require(screen.pc == null && offer != null);
        Computer.validate(screen.self, name, lan, port);
        SecretKey secret = offer.confirm(screen.self, suffix);
        invalidate();
        try {
            require(keys.discovery() == null);
            keys.install(secret);
            LanPair connection = new LanPair(screen.self.pin(), offer.peer(), keys.discovery());
            Computer pc = new Computer(screen.self, name, lan, port, connection);
            return commit(new Profile(screen.self, pc, null, 0, false));
        } catch (GeneralSecurityException | RuntimeException error) {
            throw new IOException("Cannot save this computer", error);
        }
    }

    synchronized Profile network(Profile screen, Ipv4Lan lan, int port) throws IOException {
        check(screen);
        require(screen.pc != null);
        Computer changed = new Computer(screen.self, screen.pc.name, lan, port, screen.pc.pair);
        return commit(
                new Profile(
                        screen.self,
                        changed,
                        screen.last,
                        screen.checkedMillis,
                        screen.needsCheck));
    }

    /** Persist the need to re-read this ID before any action can reach the wire. */
    synchronized Mark mark(Profile screen, Report seen) throws IOException {
        check(screen);
        require(!screen.needsCheck && screen.last != null && screen.last.same(seen));
        Profile pending =
                commit(
                        new Profile(
                                screen.self, screen.pc, screen.last, screen.checkedMillis, true));
        return new Mark(pending, seen);
    }

    /** Not serialized. A restart cannot undo an uncertainty marker without contacting the PC. */
    static final class Mark {
        final Profile pending;
        private final Report seen;

        private Mark(Profile pending, Report seen) {
            this.pending = pending;
            this.seen = seen;
        }
    }

    synchronized Profile unsent(Mark mark, ReportSession.Call call) throws IOException {
        Profile expected = mark.pending;
        check(expected);
        require(expected.needsCheck && call.stoppedBeforeWrite(mark.seen));
        return commit(
                new Profile(
                        expected.self, expected.pc, expected.last, expected.checkedMillis, false));
    }

    synchronized Profile observe(Profile screen, Report fresh, long wallMillis) throws IOException {
        check(screen);
        require(fresh != null && screen.mayRead(fresh.task));
        if (screen.last != null && screen.last.task.equals(fresh.task))
            screen.last.requireSuccessor(fresh);
        ReportData summary = new ReportData(fresh.task, ByteBuffer.wrap(fresh.fields()));
        return commit(new Profile(screen.self, screen.pc, summary, wallMillis, false));
    }

    /** Issue before opening the dialog. A new read, write or dialog invalidates it. */
    synchronized Erase requestErase(Profile screen) throws IOException {
        if (screen == null) require(failedOpen);
        else check(screen);
        return pendingErase = new Erase();
    }

    synchronized void forget(Erase confirmation) throws IOException {
        require(confirmation != null && confirmation == pendingErase);
        invalidate();
        try {
            keys.erase();
            require(keys.empty());
            file.delete();
            require(file.read() == null);
            opened = true;
        } catch (GeneralSecurityException | RuntimeException error) {
            throw new IOException("Cannot clear this phone profile", error);
        }
    }

    private Profile commit(Profile next) throws IOException {
        invalidate();
        try {
            byte[] record = PhoneRecord.seal(keys.storage(false), next);
            require(record.length <= MAX_FILE);
            file.write(record);
            require(Arrays.equals(record, file.read()));
            current = next;
            opened = true;
            return next;
        } catch (GeneralSecurityException | RuntimeException error) {
            throw new IOException("Cannot save this phone profile", error);
        }
    }

    synchronized void check(Profile screen) throws IOException {
        require(opened && screen != null && screen == current);
    }

    static void require(boolean valid) throws IOException {
        if (!valid) throw new IOException("Phone profile unavailable");
    }
}
