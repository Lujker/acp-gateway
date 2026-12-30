package io.github.lujker.acpgw.lan;

import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.security.keystore.KeyProtection;

import java.io.IOException;
import java.security.GeneralSecurityException;
import java.security.Key;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.cert.Certificate;
import java.security.spec.ECGenParameterSpec;

import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;

/** No software fallback. This provider owns the phone signing key and the two secret keys. */
final class AndroidKeys implements PhoneStore.Keys {
    private static final String PROVIDER = "AndroidKeyStore";
    private static final String SIGN = "acp.lan.phone.v1",
            DATA = "acp.lan.record.v1",
            FIND = "acp.lan.pair.v1";
    private KeyStore loaded;

    private KeyStore store() throws GeneralSecurityException {
        if (loaded == null) {
            KeyStore keys = KeyStore.getInstance(PROVIDER);
            try {
                keys.load(null);
            } catch (IOException error) {
                throw new GeneralSecurityException("Device keystore unavailable", error);
            }
            loaded = keys;
        }
        return loaded;
    }

    static KeyGenParameterSpec signingSpec() {
        return new KeyGenParameterSpec.Builder(SIGN, KeyProperties.PURPOSE_SIGN)
                .setAlgorithmParameterSpec(new ECGenParameterSpec("secp256r1"))
                // TLS may pass a digest it already computed to NONEwithECDSA.
                .setDigests(KeyProperties.DIGEST_SHA256, KeyProperties.DIGEST_NONE)
                .build();
    }

    static KeyGenParameterSpec storageSpec() {
        return new KeyGenParameterSpec.Builder(
                        DATA, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .setRandomizedEncryptionRequired(true)
                .build();
    }

    static KeyProtection discoverySpec() {
        return new KeyProtection.Builder(KeyProperties.PURPOSE_SIGN)
                .setDigests(KeyProperties.DIGEST_SHA256)
                .build();
    }

    @Override
    public boolean empty() throws GeneralSecurityException {
        KeyStore keys = store();
        return !keys.containsAlias(SIGN) && !keys.containsAlias(DATA) && !keys.containsAlias(FIND);
    }

    private void absent(String name) throws GeneralSecurityException {
        if (store().containsAlias(name))
            throw new GeneralSecurityException("A phone key already exists");
    }

    private Key get(String name) throws GeneralSecurityException {
        Key key = store().getKey(name, null);
        if (key == null || key.getEncoded() != null)
            throw new GeneralSecurityException("Expected a non-exportable key");
        return key;
    }

    @Override
    public KeyPair signing(boolean create) throws GeneralSecurityException {
        if (create) {
            absent(SIGN);
            KeyPairGenerator generator =
                    KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, PROVIDER);
            generator.initialize(signingSpec());
            generator.generateKeyPair();
        }
        Certificate cert = store().getCertificate(SIGN);
        Key key = get(SIGN);
        if (cert == null
                || !(key instanceof PrivateKey)
                || !KeyProperties.KEY_ALGORITHM_EC.equals(key.getAlgorithm()))
            throw new GeneralSecurityException("Missing phone identity");
        return new KeyPair(cert.getPublicKey(), (PrivateKey) key);
    }

    private SecretKey secret(String name, String algorithm) throws GeneralSecurityException {
        Key key = get(name);
        if (!(key instanceof SecretKey) || !algorithm.equalsIgnoreCase(key.getAlgorithm()))
            throw new GeneralSecurityException("Unexpected device key type");
        return (SecretKey) key;
    }

    @Override
    public SecretKey storage(boolean create) throws GeneralSecurityException {
        if (create) {
            absent(DATA);
            KeyGenerator generator =
                    KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, PROVIDER);
            generator.init(storageSpec());
            generator.generateKey();
        }
        return secret(DATA, KeyProperties.KEY_ALGORITHM_AES);
    }

    @Override
    public SecretKey discovery() throws GeneralSecurityException {
        return store().containsAlias(FIND)
                ? secret(FIND, KeyProperties.KEY_ALGORITHM_HMAC_SHA256)
                : null;
    }

    @Override
    public void install(SecretKey secret) throws GeneralSecurityException {
        absent(FIND);
        if (!KeyProperties.KEY_ALGORITHM_HMAC_SHA256.equalsIgnoreCase(secret.getAlgorithm()))
            throw new GeneralSecurityException("Expected a discovery key");
        store().setEntry(FIND, new KeyStore.SecretKeyEntry(secret), discoverySpec());
    }

    @Override
    public void erase() throws GeneralSecurityException {
        KeyStore keys = store();
        for (String name : new String[] {DATA, FIND, SIGN}) {
            if (keys.containsAlias(name)) keys.deleteEntry(name);
        }
    }
}
