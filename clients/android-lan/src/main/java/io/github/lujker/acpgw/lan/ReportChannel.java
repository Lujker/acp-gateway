package io.github.lujker.acpgw.lan;

import java.io.Closeable;
import java.io.IOException;
import java.security.GeneralSecurityException;

/** A single request. Closing before or during exchange must cancel the call. */
interface ReportChannel extends Closeable {
    Report exchange() throws IOException, GeneralSecurityException;

    @Override
    void close();
}
