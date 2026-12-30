package io.github.lujker.acpgw.lan;

import android.content.ClipData;
import android.content.ContentResolver;
import android.content.Intent;
import android.net.Uri;
import android.os.CancellationSignal;
import android.os.ParcelFileDescriptor;

import java.io.Closeable;
import java.io.IOException;
import java.security.cert.CertificateException;
import java.util.Arrays;

/** One system picker result on one phone. Never persist the URI or accept incoming file intents. */
final class LocalDocument implements Closeable {
    private final boolean reading;
    private final String name;
    private final byte[] fingerprint;
    private final CancellationSignal cancel = new CancellationSignal();
    private boolean chosen;
    private Uri document;

    static LocalDocument export(PhoneStore.Profile profile) throws IOException {
        return new LocalDocument(profile, false);
    }

    static LocalDocument importKey(PhoneStore.Profile profile) throws IOException {
        return new LocalDocument(profile, true);
    }

    private LocalDocument(PhoneStore.Profile profile, boolean reading) throws IOException {
        if (profile == null || profile.pc != null) throw unavailable();
        this.reading = reading;
        name = profile.self.name;
        fingerprint = profile.self.pin();
    }

    Intent picker() {
        Intent request =
                new Intent(reading ? Intent.ACTION_OPEN_DOCUMENT : Intent.ACTION_CREATE_DOCUMENT)
                        .addCategory(Intent.CATEGORY_OPENABLE)
                        .setType(reading ? "*/*" : "application/x-pem-file")
                        .putExtra(Intent.EXTRA_LOCAL_ONLY, true);
        if (!reading) request.putExtra(Intent.EXTRA_TITLE, name + ".pem");
        return request;
    }

    synchronized void selected(Intent result) throws IOException {
        if (chosen || cancel.isCanceled()) throw unavailable();
        chosen = true;
        if (result == null) throw unavailable();
        Uri uri = result.getData();
        int rights =
                Intent.FLAG_GRANT_READ_URI_PERMISSION
                        | (reading ? 0 : Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
        if (uri == null
                || !ContentResolver.SCHEME_CONTENT.equals(uri.getScheme())
                || uri.getAuthority() == null
                || uri.getAuthority().isEmpty()
                || (result.getFlags() & rights) != rights) throw unavailable();
        ClipData items = result.getClipData();
        if (items != null
                && (items.getItemCount() != 1 || !uri.equals(items.getItemAt(0).getUri())))
            throw unavailable();
        document = uri;
    }

    /**
     * Only on the profile worker. The activity must close a returned offer if no longer visible.
     */
    PairOffer transfer(PhoneStore.Profile profile, ContentResolver resolver) throws IOException {
        Uri uri;
        synchronized (this) {
            uri = document;
            document = null;
        }
        if (uri == null
                || cancel.isCanceled()
                || profile == null
                || profile.pc != null
                || !Arrays.equals(fingerprint, profile.self.pin())) throw unavailable();
        PairOffer offer = null;
        try (ParcelFileDescriptor file =
                resolver.openFileDescriptor(uri, reading ? "r" : "rw", cancel)) {
            if (file == null
                    || file.getStatSize() != (reading ? LanPair.FILE_BYTES : 0)
                    || cancel.isCanceled()) throw unavailable();
            if (reading) {
                try (ParcelFileDescriptor.AutoCloseInputStream input =
                        new ParcelFileDescriptor.AutoCloseInputStream(file)) {
                    offer = PairOffer.read(profile.self, input);
                }
            } else {
                byte[] pem = profile.self.publicPem();
                try (ParcelFileDescriptor.AutoCloseOutputStream out =
                        new ParcelFileDescriptor.AutoCloseOutputStream(file)) {
                    if (out.getChannel().position() != 0
                            || out.getChannel().size() != 0
                            || cancel.isCanceled()) throw unavailable();
                    out.write(pem);
                    out.getChannel().force(true);
                    if (out.getChannel().size() != pem.length) throw unavailable();
                }
            }
            if (cancel.isCanceled()) throw unavailable();
            return offer;
        } catch (IOException | CertificateException | RuntimeException error) {
            if (offer != null) offer.close();
            throw new IOException("Cannot transfer the local file", error);
        }
    }

    @Override
    public void close() {
        synchronized (this) {
            document = null;
            chosen = true;
        }
        cancel.cancel();
    }

    private static IOException unavailable() {
        return new IOException("Choose one local file");
    }
}
