package io.github.lujker.acpgw.lan;

import static io.github.lujker.acpgw.lan.PhoneStore.require;

import io.github.lujker.acpgw.lan.PhoneStore.Computer;
import io.github.lujker.acpgw.lan.PhoneStore.Profile;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.security.GeneralSecurityException;
import java.util.Arrays;

import javax.crypto.Cipher;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/** Versioned, authenticated local record. Private keys and live permissions never enter it. */
final class PhoneRecord {
    private static final String AES = "AES/GCM/NoPadding";
    private static final int IV = 12, TAG = 16;
    private static final byte[] FORMAT = {'A', 'C', 'P', 'L', 1};

    private PhoneRecord() {}

    static byte[] seal(SecretKey storage, Profile profile)
            throws IOException, GeneralSecurityException {
        ByteArrayOutputStream data = new ByteArrayOutputStream();
        try (DataOutputStream out = new DataOutputStream(data)) {
            out.writeUTF(profile.self.name);
            byte[] der = profile.self.certificate.getEncoded();
            require(der.length > 0 && der.length <= 8192);
            out.writeShort(der.length);
            out.write(der);
            Computer pc = profile.pc;
            out.writeBoolean(pc != null);
            if (pc != null) {
                out.writeUTF(pc.name);
                out.write(pc.pair.peer());
                out.writeUTF(pc.lan.toString());
                out.writeShort(pc.port);
            }
            out.writeBoolean(profile.last != null);
            if (profile.last != null) {
                out.writeUTF(profile.last.task);
                out.write(profile.last.fields());
                out.writeLong(profile.checkedMillis);
                out.writeBoolean(profile.needsCheck);
            }
        }
        Cipher cipher = Cipher.getInstance(AES);
        cipher.init(Cipher.ENCRYPT_MODE, storage);
        cipher.updateAAD(FORMAT);
        byte[] iv = cipher.getIV();
        require(iv != null && iv.length == IV);
        byte[] encrypted = cipher.doFinal(data.toByteArray());
        return ByteBuffer.allocate(FORMAT.length + IV + encrypted.length)
                .put(FORMAT)
                .put(iv)
                .put(encrypted)
                .array();
    }

    static Profile open(PhoneStore.Keys keys, byte[] record)
            throws IOException, GeneralSecurityException {
        int start = FORMAT.length + IV;
        require(record.length > start + TAG && record.length <= PhoneStore.MAX_FILE);
        require(Arrays.equals(FORMAT, Arrays.copyOf(record, FORMAT.length)));
        Cipher cipher = Cipher.getInstance(AES);
        cipher.init(
                Cipher.DECRYPT_MODE,
                keys.storage(false),
                new GCMParameterSpec(TAG * 8, record, FORMAT.length, IV));
        cipher.updateAAD(FORMAT);
        byte[] plain = cipher.doFinal(record, start, record.length - start);
        try (DataInputStream in = new DataInputStream(new ByteArrayInputStream(plain))) {
            String phone = in.readUTF();
            require(phone.matches("phone_[0-9a-f]{12}"));
            int length = in.readUnsignedShort();
            require(length > 0 && length <= 8192);
            ClientIdentity self =
                    ClientIdentity.restore(phone, keys.signing(false), bytes(in, length));
            Computer pc = null;
            SecretKey discovery = keys.discovery();
            if (flag(in)) {
                String name = in.readUTF();
                LanPair pair = new LanPair(self.pin(), bytes(in, 32), discovery);
                pc =
                        new Computer(
                                self,
                                name,
                                Ipv4Lan.parse(in.readUTF()),
                                in.readUnsignedShort(),
                                pair);
            } else require(discovery == null);
            ReportData last = null;
            long checked = 0;
            boolean uncertain = false;
            if (flag(in)) {
                last = new ReportData(in.readUTF(), ByteBuffer.wrap(bytes(in, ReportData.BYTES)));
                checked = in.readLong();
                uncertain = flag(in);
            }
            require(in.read() == -1);
            return new Profile(self, pc, last, checked, uncertain);
        } finally {
            Arrays.fill(plain, (byte) 0);
        }
    }

    private static boolean flag(DataInputStream in) throws IOException {
        int value = in.readUnsignedByte();
        require(value <= 1);
        return value == 1;
    }

    private static byte[] bytes(DataInputStream in, int length) throws IOException {
        byte[] value = new byte[length];
        in.readFully(value);
        return value;
    }
}
