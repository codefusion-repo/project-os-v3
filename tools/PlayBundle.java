// Executed as JDK 17 source with the managed Android SDK's AAPT2 protobuf classes.
import com.android.aapt.Resources;
import java.io.OutputStream;
import java.security.MessageDigest;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.jar.JarFile;

class PlayBundle {
    static void require(boolean valid) {
        if (!valid) throw new IllegalArgumentException();
    }

    public static void main(String[] args) throws Exception {
        java.security.cert.Certificate seenSigner = null;
        var seen = new HashSet<String>();
        try (var jar = new JarFile(args[0], true)) {
            var entries = jar.entries();
            while (entries.hasMoreElements()) {
                var entry = entries.nextElement();
                String name = entry.getName();
                require(seen.add(name));
                if (entry.isDirectory() || name.matches("(?i)META-INF/(MANIFEST\\.MF|[^/]+\\.(SF|RSA|DSA|EC))"))
                    continue;
                // The JDK verifies the signature only after the entry has been consumed.
                try (var content = jar.getInputStream(entry)) {
                    content.transferTo(OutputStream.nullOutputStream());
                }
                var signers = entry.getCodeSigners();
                require(signers != null && signers.length == 1);
                var signer = signers[0].getSignerCertPath().getCertificates().get(0);
                if (seenSigner == null) {
                    var digest = MessageDigest.getInstance("SHA-256").digest(signer.getEncoded());
                    require(HexFormat.of().formatHex(digest).equals(args[3]));
                    seenSigner = signer;
                }
                require(seenSigner.equals(signer));
            }
            require(seen.contains("BundleConfig.pb"));
            var manifest = jar.getJarEntry("base/manifest/AndroidManifest.xml");
            require(manifest != null && manifest.getSize() > 0 && manifest.getSize() <= 16 * 1024 * 1024);
            try (var stream = jar.getInputStream(manifest)) {
                var xml = Resources.XmlNode.parseFrom(stream).getElement();
                require(xml.getName().equals("manifest"));
                boolean app = false, version = false;
                for (var attr : xml.getAttributeList()) {
                    if (attr.getNamespaceUri().isEmpty() && attr.getName().equals("package")) {
                        require(!app && attr.getValue().equals(args[1]));
                        app = true;
                    }
                    if (attr.getNamespaceUri().equals("http://schemas.android.com/apk/res/android")
                            && attr.getName().equals("versionCode")) {
                        var value = attr.getCompiledItem().getPrim();
                        int code = value.hasIntDecimalValue() ? value.getIntDecimalValue() : value.getIntHexadecimalValue();
                        require(!version && code == Integer.parseInt(args[2]));
                        version = true;
                    }
                }
                require(app && version);
            }
        }
        System.out.println("BUNDLE_VERIFIED");
    }
}
