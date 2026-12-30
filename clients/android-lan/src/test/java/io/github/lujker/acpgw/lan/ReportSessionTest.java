package io.github.lujker.acpgw.lan;

import static io.github.lujker.acpgw.lan.Report.Op.*;
import static io.github.lujker.acpgw.lan.ReportTest.*;

import static org.junit.Assert.*;

import org.junit.Test;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.util.concurrent.atomic.AtomicLong;

public final class ReportSessionTest {
    private final AtomicLong time = new AtomicLong(1000);
    private final ReportSession session = new ReportSession(ID, time::get);

    private Report read(int state, int rights) throws IOException {
        ReportSession.Call call = session.read();
        byte[] sent = call.take(CHALLENGE, Report.V2);
        return call.finish(sample(sent, state, rights));
    }

    @Test
    public void buttonTargetsExactlyOneObservationAndOneRequest() throws Exception {
        assertFalse(session.allows(RUN, null));
        Report earlier = read(0, 7);
        Report current = read(0, 7);
        assertThrows(IOException.class, () -> session.act(RUN, earlier));
        assertThrows(IOException.class, () -> session.act(ASK, current));
        assertThrows(IOException.class, () -> session.act(SHOW, current));
        ReportSession.Call call = session.act(CANCEL, current);
        assertThrows(IOException.class, () -> session.act(CANCEL, current));
        assertThrows(IOException.class, session::read);
        byte[] sent = call.take(CHALLENGE, Report.V2);
        assertThrows(IOException.class, () -> call.take(CHALLENGE, Report.V2));
        Report cancelled = call.finish(sample(sent, 4, 1));
        assertSame(cancelled, session.last());
        assertFalse(session.allows(RUN, cancelled));
        assertThrows(IOException.class, () -> call.finish(sample(sent, 4, 1)));
    }

    @Test
    public void transitTimeAndTheShorterBudgetCountAgainstActions() throws Exception {
        ReportSession.Call read = session.read();
        byte[] sent = read.take(CHALLENGE, Report.V2);
        time.addAndGet(1550);
        Report result = read.finish(sample(sent, 0, 7));
        assertTrue(session.allows(CANCEL, result));
        assertEquals(0, session.ageSeconds());
        time.addAndGet(2400);
        assertEquals(2, session.ageSeconds());
        ReportSession.Call cancel = session.act(CANCEL, result);
        time.addAndGet(51);
        assertThrows(IOException.class, () -> cancel.take(CHALLENGE, Report.V2));
        cancel.fail();
        assertFalse(session.uncertain());
        assertFalse(session.allows(CANCEL, result));
        ReportSession.Call next = session.read();
        byte[] packet = next.take(CHALLENGE, Report.V2);
        byte[] reply = sample(packet, 0, 3);
        ByteBuffer.wrap(reply).putShort(113, (short) 2);
        Report fresh = next.finish(reply);
        time.addAndGet(1000);
        assertFalse(session.allows(RUN, fresh));
    }

    @Test
    public void noAutomaticRetryAfterAnUncertainWrite() throws Exception {
        Report ready = read(0, 3);
        ReportSession.Call run = session.act(RUN, ready);
        run.take(CHALLENGE, Report.V2);
        run.fail();
        assertTrue(session.uncertain());
        assertTrue(session.stale());
        assertSame(ready, session.last());
        assertThrows(IOException.class, () -> session.act(RUN, ready));
        time.addAndGet(56000);
        assertEquals(56, session.ageSeconds());
        ReportSession.Call missing = session.read();
        missing.fail();
        assertTrue(session.uncertain());
        Report report = read(2, 1);
        assertFalse(session.uncertain());
        assertEquals(47, report.passed);
        assertFalse(session.allows(RUN, report));
    }

    @Test
    public void backgroundLogoutAndNewProcessCannotReuseThePreviousCall() throws Exception {
        Report ready = read(0, 9);
        ReportSession.Call ask = session.act(ASK, ready);
        byte[] packet = ask.take(CHALLENGE, Report.V2);
        session.pause();
        assertTrue(session.uncertain());
        ReportSession.Call refresh = session.read();
        assertThrows(IOException.class, () -> ask.finish(sample(packet, 0, 17)));
        ask.fail();
        assertTrue(session.busy());
        byte[] reply = refresh.take(CHALLENGE, Report.V2);
        assertTrue(refresh.finish(sample(reply, 0, 17)).pending());
        session.close();
        assertNull(session.last());
        assertThrows(IOException.class, session::read);
        ReportSession afterRestart = new ReportSession(ID, time::get);
        assertNull(afterRestart.last());
        assertThrows(IOException.class, () -> afterRestart.act(ASK, ready));
    }

    @Test
    public void readOnlyLegacyAndFailedNegotiationCannotSendAnAction() throws Exception {
        ReportSession.Call old = session.read();
        byte[] sent = old.take(CHALLENGE, Report.V1);
        Report view = old.finish(sample(sent, 0, 0));
        assertFalse(session.allows(RUN, view));
        Report ready = read(0, 3);
        ReportSession.Call run = session.act(RUN, ready);
        assertThrows(IOException.class, () -> run.take(CHALLENGE, Report.V1));
        assertFalse(session.busy());
        assertTrue(session.stale());
        assertThrows(IOException.class, () -> run.take(CHALLENGE, Report.V2));
        assertThrows(IOException.class, () -> session.act(RUN, ready));
        assertFalse(session.uncertain());
        ReportSession.Call odd = session.read();
        assertThrows(IOException.class, () -> odd.take(CHALLENGE, "http/1.1"));
        assertTrue(session.stale());
        assertFalse(session.busy());
        Report recovered = read(0, 3);
        assertTrue(session.allows(RUN, recovered));
        ReportSession.Call broken = session.act(RUN, recovered);
        assertThrows(IOException.class, () -> broken.take(new byte[8], Report.V2));
        assertThrows(IOException.class, () -> broken.take(CHALLENGE, Report.V2));
        assertFalse(session.busy());
    }

    @Test
    public void delayedResponsesAndClockDiscontinuitiesRequireAnotherRead() throws Exception {
        Report ready = read(0, 3);
        time.addAndGet(100);
        assertTrue(session.allows(RUN, ready));
        time.addAndGet(-25);
        assertFalse(session.allows(RUN, ready));
        time.addAndGet(200);
        assertFalse(session.allows(RUN, ready));
        assertEquals(-1, session.ageSeconds());
        ReportSession.Call call = session.read();
        byte[] sent = call.take(CHALLENGE, Report.V2);
        time.addAndGet(14000);
        assertThrows(IOException.class, () -> call.finish(sample(sent, 2, 1)));
        assertSame(ready, session.last());
    }

    @Test
    public void aTerminalResultCannotBeReplacedByAnotherObservationOfTheSameId() throws Exception {
        Report settled = read(2, 1);
        assertThrows(IOException.class, () -> read(0, 7));
        assertSame(settled, session.last());
        assertTrue(session.stale());
        ReportSession.Call refresh = session.read();
        byte[] packet = refresh.take(CHALLENGE, Report.V2);
        byte[] reply = sample(packet, 2, 1);
        ByteBuffer.wrap(reply).putInt(58, 48);
        assertThrows(IOException.class, () -> refresh.finish(reply));
        assertSame(settled, session.last());
    }
}
