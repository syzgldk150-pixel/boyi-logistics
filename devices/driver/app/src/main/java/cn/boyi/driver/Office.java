package cn.boyi.driver;

import android.content.SharedPreferences;
import android.util.Base64;
import java.net.*;
import java.io.*;
import java.security.*;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import javax.net.ssl.*;
import org.json.JSONObject;
import static java.nio.charset.StandardCharsets.UTF_8;

/** LAN only. Pairing pins the exact office certificate carried by the one-use QR code. */
final class Office {
    private final SharedPreferences prefs;
    Office(SharedPreferences prefs) { this.prefs = prefs; }
    private SSLSocketFactory factory(String pin) throws Exception {
        SSLContext ssl = SSLContext.getInstance("TLS");
        byte[] expected = Base64.decode(pin, Base64.URL_SAFE | Base64.NO_WRAP);
        ssl.init(null, new TrustManager[]{new X509TrustManager() {
            public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
            public void checkClientTrusted(X509Certificate[] c, String t) throws CertificateException {
                throw new CertificateException();
            }
            public void checkServerTrusted(X509Certificate[] c, String t) throws CertificateException {
                if (c == null || c.length != 1) throw new CertificateException();
                c[0].checkValidity();
                try {
                    if (!MessageDigest.isEqual(expected, MessageDigest.getInstance("SHA-256").digest(c[0].getEncoded())))
                        throw new CertificateException();
                } catch (NoSuchAlgorithmException e) { throw new CertificateException(e); }
            }
        }}, null);
        return ssl.getSocketFactory();
    }
    JSONObject call(String action, JSONObject data) throws Exception {
        if (!action.matches("pair|list|claim|release|print|proof")) throw new IOException();
        String address = prefs.getString("address", "");
        String pin = prefs.getString("pin", "");
        boolean pairing = action.equals("pair");
        if (pairing) {
            String[] parts = data.getString("qr").split("\\|",-1);
            if (parts.length != 4 || !"BOYI1".equals(parts[0]) ||
                    !parts[1].matches("[0-9]{1,3}(\\.[0-9]{1,3}){3}") ||
                    !InetAddress.getByName(parts[1]).isSiteLocalAddress() ||
                    !parts[2].matches("[A-Za-z0-9_-]{43}") || !parts[3].matches("[A-Za-z0-9_-]{32}"))
                return new JSONObject().put("error","请扫描办公室助手上的配对码");
            address = parts[1]; pin = parts[2];
            data = new JSONObject().put("ticket", parts[3]).put("expected", data.optString("expected"));
        }
        if (address.isEmpty()) return new JSONObject().put("error","请先扫码绑定办公室");
        HttpsURLConnection conn = (HttpsURLConnection)new URL("https://" + address + ":18443/v1/" + action)
                .openConnection(Proxy.NO_PROXY);
        try {
            conn.setSSLSocketFactory(factory(pin));
            conn.setUseCaches(false);
            conn.setInstanceFollowRedirects(false);
            conn.setConnectTimeout(4500);
            conn.setReadTimeout(action.equals("print") ? 60000 : 16000);
            conn.setRequestMethod("POST");
            conn.setRequestProperty("Content-Type","application/json");
            if (!pairing) conn.setRequestProperty("Authorization","Bearer " + prefs.getString("session",""));
            conn.setDoOutput(true);
            byte[] body = data.toString().getBytes(UTF_8);
            conn.setFixedLengthStreamingMode(body.length);
            try (OutputStream stream = conn.getOutputStream()) { stream.write(body); }
            int status = conn.getResponseCode();
            if (status == 401) return new JSONObject().put("error","绑定已过期，请重新扫描办公室配对码");
            if (status != 200) throw new IOException();
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            try (InputStream in = conn.getInputStream()) {
                byte[] buf = new byte[8192];
                int n;
                while ((n = in.read(buf)) != -1) {
                    if (out.size() + n > 8000000) throw new IOException();
                    out.write(buf, 0, n);
                }
            }
            JSONObject result = new JSONObject(out.toString("UTF-8"));
            if (pairing && !result.has("error")) {
                if (!prefs.edit().putString("address",address).putString("pin",pin)
                        .putString("session",result.getString("session")).commit()) throw new IOException();
            }
            result.remove("session");
            return result;
        } finally { conn.disconnect(); }
    }
}
