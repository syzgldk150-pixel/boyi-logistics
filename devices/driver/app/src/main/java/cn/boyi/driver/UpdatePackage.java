package cn.boyi.driver;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Arrays;
import java.util.function.IntConsumer;

/** Validate the release and the download independently of WebView and Android UI state. */
final class UpdatePackage {
    final int code, size;
    final String name, digest;
    static final String MIME = "application/vnd.android.package-archive";

    UpdatePackage(String appId, long current, String packageName, int code, String name, int size, String digest) {
        if (!appId.equals(packageName) || code <= current || code > 2_100_000_000
                || !name.matches("[0-9]+\\.[0-9]+\\.[0-9]+") || size < 1 || size > 64*1024*1024
                || !digest.matches("[0-9a-f]{64}")) throw new IllegalArgumentException();
        this.code = code;
        this.size = size;
        this.name = name;
        this.digest = digest;
    }

    void copy(InputStream input, OutputStream output, long length, IntConsumer progress)
            throws IOException, NoSuchAlgorithmException {
        if (length != -1 && length != size) throw new IOException("length");
        MessageDigest sha = MessageDigest.getInstance("SHA-256");
        byte[] buffer = new byte[64*1024];
        int total = 0, last = 0, count;
        long started = System.nanoTime();
        while ((count = input.read(buffer)) != -1) {
            if (Thread.currentThread().isInterrupted() || System.nanoTime() - started > 180_000_000_000L)
                throw new IOException("timeout");
            if (total + count > size) throw new IOException("oversize");
            output.write(buffer,0,count);
            sha.update(buffer,0,count);
            total += count;
            int percent = (int)(total * 100L / size);
            if (percent > last && percent < 100) {
                last = percent;
                progress.accept(percent);
            }
        }
        if (total != size) throw new IOException("truncated");
        byte[] expected = new byte[32];
        for (int i=0;i<expected.length;i++)
            expected[i]=(byte)Integer.parseInt(digest.substring(i*2,i*2+2),16);
        if (!MessageDigest.isEqual(expected, sha.digest())) throw new IOException("digest");
    }

    boolean matches(String installedPackage, String archivePackage, long archiveCode, String archiveName,
                    Object[] installedSigners, Object[] archiveSigners) {
        return installedPackage.equals(archivePackage) && archiveCode == code && name.equals(archiveName)
                && installedSigners!=null && installedSigners.length==1
                && installedSigners[0]!=null && Arrays.equals(installedSigners,archiveSigners);
    }
}
