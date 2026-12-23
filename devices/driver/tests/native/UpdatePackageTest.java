package cn.boyi.driver;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.security.MessageDigest;
import java.util.HexFormat;

/** Exercise the same bounded stream and identity checks used by the Android updater. */
public final class UpdatePackageTest {
    private static final String ID = "cn.boyi.driver";
    private static final String VERSION = "2.3.7";
    private static final Object[] SIGNER = {"sample-signature"};
    private static final byte[] BODY = new byte[158732];
    private static final String SHA = digestOf(BODY);

    private static String digestOf(byte[] data) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(data));
        } catch (Exception e) { throw new AssertionError(e); }
    }

    private static void check(boolean ok) {
        if (!ok) throw new AssertionError();
    }

    private static void invalid(String name, int code, String version, int size, String digest) {
        try {
            new UpdatePackage(ID,16,name,code,version,size,digest);
            throw new AssertionError("Invalid manifest accepted");
        } catch (IllegalArgumentException expected) { }
    }

    private static void refused(UpdatePackage pkg, byte[] input, long length) throws Exception {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        try {
            pkg.copy(new ByteArrayInputStream(input),out,length,p -> {});
            throw new AssertionError("Invalid download accepted");
        } catch (IOException expected) {
            check(out.size() <= pkg.size);
        }
    }

    public static void main(String[] args) throws Exception {
        invalid("different.app",17,VERSION,200,SHA);
        invalid(ID,16,VERSION,200,SHA);
        invalid(ID,15,VERSION,200,SHA);
        invalid(ID,17,"2.3",200,SHA);
        invalid(ID,17,VERSION,0,SHA);
        invalid(ID,17,VERSION,64*1024*1024+1,SHA);
        invalid(ID,17,VERSION,200,"../another.apk");
        UpdatePackage pkg = new UpdatePackage(ID,16,ID,17,VERSION,BODY.length,SHA);
        for (int length : new int[]{BODY.length,-1}) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            int[] last={0};
            pkg.copy(new ByteArrayInputStream(BODY),out,length,p->{
                check(p>last[0] && p<100);
                last[0]=p;
            });
            check(last[0]>0 && SHA.equals(digestOf(out.toByteArray())));
        }
        refused(pkg,BODY,BODY.length+1);
        refused(pkg,new byte[BODY.length-1],-1);
        refused(pkg,new byte[BODY.length+1],-1);
        byte[] corrupt = BODY.clone();
        corrupt[12]=1;
        refused(pkg,corrupt,BODY.length);
        Thread.currentThread().interrupt();
        refused(pkg,BODY,BODY.length);
        Thread.interrupted();
        check(pkg.matches(ID,ID,17,VERSION,SIGNER,SIGNER.clone()));
        check(!pkg.matches(ID,"other.app",17,VERSION,SIGNER,SIGNER));
        check(!pkg.matches(ID,ID,16,VERSION,SIGNER,SIGNER));
        check(!pkg.matches(ID,ID,17,"2.3.8",SIGNER,SIGNER));
        check(!pkg.matches(ID,ID,17,VERSION,SIGNER,null));
        check(!pkg.matches(ID,ID,17,VERSION,SIGNER,new Object[]{"different"}));
        check(!pkg.matches(ID,ID,17,VERSION,SIGNER,new Object[]{"sample-signature","extra"}));
        System.out.println("UpdatePackageTest passed");
    }
}
