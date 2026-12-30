package cn.boyi.driver;

import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import java.net.URL;
import java.io.*;
import java.security.KeyStore;
import javax.crypto.*;
import javax.crypto.spec.GCMParameterSpec;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONObject;
import static java.nio.charset.StandardCharsets.UTF_8;

/** Only packaged screens can call this bridge. No server URL or certificate is accepted from a QR. */
final class Office {
    private final SharedPreferences prefs;
    private static final String KEY = "boyi.delivery.v2";
    Office(SharedPreferences prefs) { this.prefs = prefs; }
    private synchronized SecretKey key() throws Exception {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        if (store.containsAlias(KEY)) return (SecretKey)store.getKey(KEY,null);
        KeyGenerator generator = KeyGenerator.getInstance("AES", "AndroidKeyStore");
        generator.init(new KeyGenParameterSpec.Builder(KEY,
            KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).setKeySize(256).build());
        return generator.generateKey();
    }
    String protect(String data, String purpose, boolean encrypt) throws Exception {
        Cipher aes = Cipher.getInstance("AES/GCM/NoPadding");
        if (encrypt) {
            aes.init(Cipher.ENCRYPT_MODE,key());
            aes.updateAAD(purpose.getBytes(UTF_8));
            return Base64.encodeToString(aes.getIV(),Base64.NO_WRAP)+"."+
                Base64.encodeToString(aes.doFinal(data.getBytes(UTF_8)),Base64.NO_WRAP);
        }
        String[] parts = data.split("\\.",2);
        aes.init(Cipher.DECRYPT_MODE,key(),new GCMParameterSpec(128,Base64.decode(parts[0],Base64.NO_WRAP)));
        aes.updateAAD(purpose.getBytes(UTF_8));
        return new String(aes.doFinal(Base64.decode(parts[1],Base64.NO_WRAP)),UTF_8);
    }
    boolean hasSession(String profile) {
        // Older installations have no recorded profile. A successful list refresh binds it.
        if (profile == null || profile.isEmpty() || prefs.getString("deviceV2","").isEmpty()) return false;
        return profile.equals(prefs.getString("driverProfileV2",profile));
    }
    private HttpsURLConnection post(String action, JSONObject data, String session, int timeout) throws Exception {
        HttpsURLConnection conn = (HttpsURLConnection)new URL("https://boyi.homes/api/driver/v1/"+action).openConnection();
        try {
            conn.setUseCaches(false);
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(6500);
            conn.setReadTimeout(timeout);
            conn.setRequestMethod("POST");
            conn.setRequestProperty("Content-Type","application/json");
            conn.setRequestProperty("X-Boyi-Pool-Protocol","2");
            if (session != null) conn.setRequestProperty("Authorization","Bearer "+protect(session,"session",false));
            conn.setDoOutput(true);
            byte[] body = data.toString().getBytes(UTF_8);
            conn.setFixedLengthStreamingMode(body.length);
            try (OutputStream stream = conn.getOutputStream()) { stream.write(body); }
            return conn;
        } catch (Exception e) {
            conn.disconnect();
            throw e;
        }
    }
    HttpsURLConnection download(int code, String digest) throws Exception {
        String session = prefs.getString("deviceV2","");
        if (session.isEmpty()) throw new IOException();
        return post("app-download",new JSONObject().put("versionCode",code).put("sha256",digest),session,20000);
    }
    JSONObject call(String action, JSONObject data) throws Exception {
        if (!action.matches("recognize|logout|login|pair|list|scan-lookup|scan-claim|claim|release|print|print-status|history|proof|issue|account|monthly|apply-fee|reconcile|route|contact|app-update")) throw new IOException();
        boolean pairing = action.equals("pair") || action.equals("login");
        if (action.equals("pair")) {
            String[] parts = data.getString("qr").split("\\|",-1);
            if (parts.length != 2 || !"BOYI2".equals(parts[0]) || !parts[1].matches("[A-Za-z0-9_-]{43}"))
                return new JSONObject().put("error","请扫描博益后台的司机绑定码");
            data = new JSONObject().put("ticket", parts[1]).put("expected",data.optString("expected"));
        }
        String session = prefs.getString("deviceV2","");
        if (!pairing && session.isEmpty()) return new JSONObject().put("error","请先登录司机账号").put("expired",true);
        boolean update = action.equals("app-update");
        int timeout = action.startsWith("scan-") || action.equals("proof") || action.equals("route") || action.equals("contact") || action.equals("apply-fee") ? 40000 : 18000;
        HttpsURLConnection conn = post(action,data,pairing?null:session,update?6500:timeout);
        try {
            int status = conn.getResponseCode();
            // This optional concurrent read must never revoke a newer login or interrupt a photo.
            if (update && status != 200) return new JSONObject().put("error",status==401?
                "请先同步司机账号后检查更新":"暂时无法检查更新，请稍后重试");
            if (status == 401 && !pairing) {
                // Finish revocation before replying to the WebView, including on process restart.
                if (!prefs.edit().remove("deviceV2").remove("driverProfileV2").commit())
                    prefs.edit().remove("deviceV2").remove("driverProfileV2").apply();
                return new JSONObject().put("error","登录已失效，请重新登录").put("expired",true);
            }
            if (status != 200 && status!=401 && status!=400 && status!=409 && status!=503) throw new IOException();
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            try (InputStream in = status==200?conn.getInputStream():conn.getErrorStream()) {
                byte[] buf = new byte[8192];
                int n;
                while ((n = in.read(buf)) != -1) {
                    if (out.size() + n > (update?16384:8000000)) throw new IOException();
                    out.write(buf, 0, n);
                }
            }
            JSONObject result = new JSONObject(out.toString("UTF-8"));
            if (status!=200 && !result.has("error")) throw new IOException();
            if (pairing && !result.has("error")) {
                if (!prefs.edit().clear().putString("deviceV2",protect(result.getString("session"),"session",true))
                        .putString("driverProfileV2",result.getString("profile")).commit())
                    throw new IOException();
            }
            if (status == 409 && !result.has("code")) result.put("code","CONFLICT");
            if (action.equals("list") && status==200 && !result.has("error") && !prefs.contains("driverProfileV2"))
                prefs.edit().putString("driverProfileV2",result.getString("profile")).apply();
            result.remove("session");
            return result;
        } finally { conn.disconnect(); }
    }
}
