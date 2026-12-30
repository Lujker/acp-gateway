package io.github.lujker.acpgw.lan;

import org.bouncycastle.asn1.x500.X500Name;
import org.bouncycastle.asn1.x509.BasicConstraints;
import org.bouncycastle.asn1.x509.ExtendedKeyUsage;
import org.bouncycastle.asn1.x509.Extension;
import org.bouncycastle.asn1.x509.GeneralName;
import org.bouncycastle.asn1.x509.GeneralNames;
import org.bouncycastle.asn1.x509.KeyPurposeId;
import org.bouncycastle.cert.jcajce.JcaX509ExtensionUtils;
import org.bouncycastle.cert.jcajce.JcaX509v3CertificateBuilder;
import org.bouncycastle.operator.OperatorCreationException;
import org.bouncycastle.operator.jcajce.JcaContentSignerBuilder;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.math.BigInteger;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.security.AlgorithmParameters;
import java.security.GeneralSecurityException;
import java.security.KeyPair;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.Principal;
import java.security.PrivateKey;
import java.security.SecureRandom;
import java.security.cert.CertificateException;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.security.interfaces.ECPublicKey;
import java.security.spec.ECGenParameterSpec;
import java.security.spec.ECParameterSpec;
import java.util.Arrays;
import java.util.Base64;
import java.util.Collection;
import java.util.Date;
import java.util.List;
import java.util.regex.Pattern;

import javax.net.ssl.KeyManager;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLEngine;
import javax.net.ssl.SSLSocketFactory;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509ExtendedKeyManager;
import javax.net.ssl.X509TrustManager;
import javax.security.auth.x500.X500Principal;

/** One device signing key. Only the public certificate can be exported. */
final class ClientIdentity {
    private static final Pattern NAME = Pattern.compile("[a-z][a-z0-9_-]{0,63}");
    private static final String URI = "urn:acp-gateway:mesh:";
    private static final String ALIAS = "controller";
    private static final String HEX = "0123456789ABCDEF";
    final String name;
    final X509Certificate certificate;
    private final PrivateKey key;
    private final byte[] fingerprint;

    private ClientIdentity(String name, KeyPair pair, X509Certificate leaf)
            throws GeneralSecurityException {
        this.name = name;
        this.certificate = leaf;
        this.key = pair.getPrivate();
        this.fingerprint = digest(leaf);
        verifyPeer(new X509Certificate[] {leaf}, name, fingerprint);
        if (!Arrays.equals(pair.getPublic().getEncoded(), leaf.getPublicKey().getEncoded())) {
            throw new CertificateException("The saved device key changed");
        }
    }

    static boolean validName(String name) {
        return name != null && NAME.matcher(name).matches();
    }

    static ClientIdentity create(String name, KeyPair pair, long now)
            throws GeneralSecurityException, IOException {
        if (!validName(name)) throw new CertificateException("Invalid device name");
        X500Name subject = new X500Name("CN=" + name);
        BigInteger serial = new BigInteger(158, new SecureRandom()).add(BigInteger.ONE);
        JcaX509v3CertificateBuilder builder =
                new JcaX509v3CertificateBuilder(
                        subject,
                        serial,
                        new Date(now - 300_000),
                        new Date(now + 365L * 86400 * 1000),
                        subject,
                        pair.getPublic());
        builder.addExtension(Extension.basicConstraints, true, new BasicConstraints(false));
        builder.addExtension(
                Extension.subjectAlternativeName,
                false,
                new GeneralNames(
                        new GeneralName(GeneralName.uniformResourceIdentifier, URI + name)));
        builder.addExtension(
                Extension.extendedKeyUsage,
                false,
                new ExtendedKeyUsage(
                        new KeyPurposeId[] {
                            KeyPurposeId.id_kp_clientAuth, KeyPurposeId.id_kp_serverAuth
                        }));
        JcaX509ExtensionUtils ids = new JcaX509ExtensionUtils();
        builder.addExtension(
                Extension.subjectKeyIdentifier,
                false,
                ids.createSubjectKeyIdentifier(pair.getPublic()));
        builder.addExtension(
                Extension.authorityKeyIdentifier,
                false,
                ids.createAuthorityKeyIdentifier(pair.getPublic()));
        try {
            // Let JCA select the provider that actually owns the Android Keystore key.
            byte[] der =
                    builder.build(
                                    new JcaContentSignerBuilder("SHA256withECDSA")
                                            .build(pair.getPrivate()))
                            .getEncoded();
            return restore(name, pair, der);
        } catch (OperatorCreationException error) {
            throw new GeneralSecurityException("Device signing unavailable", error);
        }
    }

    static ClientIdentity restore(String name, KeyPair pair, byte[] der)
            throws GeneralSecurityException {
        if (der.length > 8192) throw new CertificateException("Invalid device certificate");
        X509Certificate certificate =
                (X509Certificate)
                        CertificateFactory.getInstance("X.509")
                                .generateCertificate(new ByteArrayInputStream(der));
        if (!Arrays.equals(der, certificate.getEncoded()))
            throw new CertificateException("Expected one certificate");
        return new ClientIdentity(name, pair, certificate);
    }

    byte[] publicPem() throws CertificateException {
        String body =
                Base64.getMimeEncoder(64, new byte[] {10}).encodeToString(certificate.getEncoded());
        return ("-----BEGIN CERTIFICATE-----\n" + body + "\n-----END CERTIFICATE-----\n")
                .getBytes(StandardCharsets.US_ASCII);
    }

    static String display(byte[] pin) {
        StringBuilder text = new StringBuilder(95);
        for (byte b : pin) {
            if (text.length() != 0) text.append(':');
            text.append(HEX.charAt((b & 255) >>> 4)).append(HEX.charAt(b & 15));
        }
        return text.toString();
    }

    byte[] pin() {
        return fingerprint.clone();
    }

    private static byte[] digest(X509Certificate certificate) throws CertificateException {
        try {
            return MessageDigest.getInstance("SHA-256").digest(certificate.getEncoded());
        } catch (NoSuchAlgorithmException missing) {
            throw new CertificateException("Certificate fingerprint unavailable", missing);
        }
    }

    /** Pin a single self-issued identity and its mesh name, independently of the changing IP. */
    static void verifyPeer(X509Certificate[] chain, String computer, byte[] pin)
            throws CertificateException {
        if (!validName(computer)
                || chain == null
                || chain.length != 1
                || chain[0] == null
                || pin == null
                || !MessageDigest.isEqual(digest(chain[0]), pin)) {
            throw new CertificateException("Unexpected local peer");
        }
        X509Certificate cert = chain[0];
        cert.checkValidity();
        X500Principal subject = new X500Principal("CN=" + computer);
        Collection<List<?>> names = cert.getSubjectAlternativeNames();
        List<String> uses = cert.getExtendedKeyUsage();
        if (!subject.equals(cert.getSubjectX500Principal())
                || !subject.equals(cert.getIssuerX500Principal())
                || names == null
                || names.size() != 1
                || !names.iterator().next().equals(Arrays.asList(6, URI + computer))
                || cert.getBasicConstraints() >= 0
                || cert.getExtensionValue("2.5.29.19") == null
                || cert.hasUnsupportedCriticalExtension()
                || uses == null
                || uses.size() != 2
                || !uses.contains("1.3.6.1.5.5.7.3.1")
                || !uses.contains("1.3.6.1.5.5.7.3.2")
                || !(cert.getPublicKey() instanceof ECPublicKey)) {
            throw new CertificateException("Unexpected local certificate profile");
        }
        try {
            AlgorithmParameters parameters = AlgorithmParameters.getInstance("EC");
            parameters.init(new ECGenParameterSpec("secp256r1"));
            ECParameterSpec named = parameters.getParameterSpec(ECParameterSpec.class);
            ECParameterSpec actual = ((ECPublicKey) cert.getPublicKey()).getParams();
            if (actual == null
                    || !named.getCurve().equals(actual.getCurve())
                    || !named.getGenerator().equals(actual.getGenerator())
                    || !named.getOrder().equals(actual.getOrder())
                    || named.getCofactor() != actual.getCofactor()) {
                throw new CertificateException("Expected a P-256 certificate");
            }
            cert.verify(cert.getPublicKey());
        } catch (GeneralSecurityException bad) {
            throw new CertificateException("Cannot verify the local identity", bad);
        }
    }

    SSLSocketFactory sockets(String computer, byte[] remote) throws GeneralSecurityException {
        certificate.checkValidity();
        byte[] expected = remote.clone();
        X509TrustManager pinned =
                new X509TrustManager() {
                    @Override
                    public void checkServerTrusted(X509Certificate[] chain, String authType)
                            throws CertificateException {
                        verifyPeer(chain, computer, expected);
                    }

                    @Override
                    public void checkClientTrusted(X509Certificate[] chain, String authType)
                            throws CertificateException {
                        throw new CertificateException("Client only");
                    }

                    @Override
                    public X509Certificate[] getAcceptedIssuers() {
                        return new X509Certificate[0];
                    }
                };
        SSLContext context = SSLContext.getInstance("TLSv1.3");
        context.init(new KeyManager[] {new ClientKeys()}, new TrustManager[] {pinned}, null);
        return context.getSocketFactory();
    }

    private final class ClientKeys extends X509ExtendedKeyManager {
        @Override
        public String[] getClientAliases(String kind, Principal[] issuers) {
            return "EC".equals(kind) ? new String[] {ALIAS} : null;
        }

        @Override
        public String chooseClientAlias(String[] kinds, Principal[] issuers, Socket socket) {
            return kinds != null && Arrays.asList(kinds).contains("EC") ? ALIAS : null;
        }

        @Override
        public String chooseEngineClientAlias(
                String[] kinds, Principal[] issuers, SSLEngine engine) {
            return chooseClientAlias(kinds, issuers, null);
        }

        @Override
        public X509Certificate[] getCertificateChain(String alias) {
            return ALIAS.equals(alias) ? new X509Certificate[] {certificate} : null;
        }

        @Override
        public PrivateKey getPrivateKey(String alias) {
            return ALIAS.equals(alias) ? key : null;
        }

        @Override
        public String[] getServerAliases(String kind, Principal[] issuers) {
            return null;
        }

        @Override
        public String chooseServerAlias(String kind, Principal[] issuers, Socket socket) {
            return null;
        }
    }
}
