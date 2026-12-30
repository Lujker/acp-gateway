package io.github.lujker.acpgw.lan;

import android.system.ErrnoException;
import android.system.Os;
import android.system.OsConstants;

import java.io.File;
import java.io.FileDescriptor;
import java.io.IOException;
import java.nio.file.Path;

/** Android's directory handle is separate from the staged, already flushed file. */
final class AndroidDirectory {
    private AndroidDirectory() {}

    static AndroidFiles journal(File directory) {
        return new AndroidFiles(directory, AndroidDirectory::sync);
    }

    private static void sync(Path parent) throws IOException {
        int flags =
                OsConstants.O_RDONLY
                        | OsConstants.O_CLOEXEC
                        | OsConstants.O_NOFOLLOW
                        | OsConstants.O_NONBLOCK;
        try {
            FileDescriptor fd = Os.open(parent.toString(), flags, 0);
            try {
                if (!OsConstants.S_ISDIR(Os.fstat(fd).st_mode))
                    throw new IOException("Application directory missing");
                Os.fsync(fd);
            } finally {
                Os.close(fd);
            }
        } catch (ErrnoException error) {
            throw new IOException("Cannot commit the local journal", error);
        }
    }
}
