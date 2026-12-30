package io.github.lujker.acpgw.lan;

import java.io.DataInputStream;
import java.io.File;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;

/** A single writer in the app's non-backed-up directory. Only a committed file is readable. */
final class AndroidFiles implements PhoneStore.Journal {
    static final String NAME = "controller.v1";
    static final String NEXT = NAME + ".next";

    @FunctionalInterface
    interface Sync {
        void flush(Path parent) throws IOException;
    }

    private final Path record, staging;
    private final Sync directory;

    AndroidFiles(File noBackupDir, Sync directory) {
        if (noBackupDir == null) throw new IllegalArgumentException("Application storage missing");
        record = noBackupDir.toPath().resolve(NAME);
        staging = record.resolveSibling(NEXT);
        this.directory = java.util.Objects.requireNonNull(directory);
    }

    @Override
    public byte[] read() throws IOException {
        if (Files.notExists(record, LinkOption.NOFOLLOW_LINKS)) {
            PhoneStore.require(Files.notExists(staging, LinkOption.NOFOLLOW_LINKS));
            return null;
        }
        PhoneStore.require(Files.isRegularFile(record, LinkOption.NOFOLLOW_LINKS));
        long size = Files.size(record);
        PhoneStore.require(size > 0 && size <= PhoneStore.MAX_FILE);
        try (DataInputStream in = new DataInputStream(Files.newInputStream(record))) {
            byte[] data = new byte[(int) size];
            in.readFully(data);
            PhoneStore.require(in.read() == -1);
            return data;
        }
    }

    @Override
    public void write(byte[] data) throws IOException {
        PhoneStore.require(data.length > 0 && data.length <= PhoneStore.MAX_FILE);
        // A crash before rename may leave an uncommitted record. Never promote it on recovery.
        Files.deleteIfExists(staging);
        try (FileChannel out =
                FileChannel.open(
                        staging, StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE)) {
            ByteBuffer pending = ByteBuffer.wrap(data);
            while (pending.hasRemaining()) PhoneStore.require(out.write(pending) > 0);
            out.force(true);
        }
        // No non-atomic fallback or delete-then-rename. PhoneStore also verifies the readback.
        Files.move(
                staging,
                record,
                StandardCopyOption.ATOMIC_MOVE,
                StandardCopyOption.REPLACE_EXISTING);
        // File contents and the name that recovery will open are separate commits. The
        // controller must not send an action if the directory update cannot be flushed.
        directory.flush(record.getParent());
    }

    @Override
    public void delete() throws IOException {
        Files.deleteIfExists(staging);
        Files.deleteIfExists(record);
        directory.flush(record.getParent());
    }
}
