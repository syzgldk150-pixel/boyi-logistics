package cn.boyi.driver;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.*;
import android.speech.tts.TextToSpeech;
import java.util.Locale;
import android.view.*;
import android.webkit.*;
import android.widget.FrameLayout;
import java.io.*;
import java.util.concurrent.*;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** All privileged calls originate in packaged resources. External maps open outside this WebView. */
public final class MainActivity extends Activity {
    private static final String HOST = "driver.boyi.invalid";
    private WebView web;
    private PermissionRequest camera;
    private ValueCallback<Uri[]> imageSelection;
    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private Office office;
    private AppUpdate updates;
    private RouteLocation location;
    private volatile boolean foreground;
    private TextToSpeech audio;
    private boolean speechReady;
    private static boolean local(Uri u) {
        return "https".equals(u.getScheme()) && HOST.equals(u.getAuthority());
    }
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        office = new Office(getSharedPreferences("office", MODE_PRIVATE));
        audio = new TextToSpeech(this, status -> {
            if (status == TextToSpeech.SUCCESS && audio != null)
                speechReady = audio.setLanguage(Locale.SIMPLIFIED_CHINESE) >= 0;
        });
        web = new WebView(this);
        updates = new AppUpdate(this,office,(status,percent,message) -> {
            if (!isDestroyed() && !isFinishing())
                web.evaluateJavascript("window.onDriverUpdate && window.onDriverUpdate("
                    +JSONObject.quote(status)+","+percent+","+JSONObject.quote(message)+")",null);
        });
        location = new RouteLocation(this, (id, data) -> {
            if (!isDestroyed() && !isFinishing())
                web.evaluateJavascript("window.onDriverLocation && window.onDriverLocation("
                        + id + "," + data + ")", null);
        });
        web.setBackgroundColor(Color.WHITE);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        // Insets must shrink the WebView viewport itself, including fixed HTML navigation.
        FrameLayout content = new FrameLayout(this);
        content.setBackgroundColor(Color.WHITE);
        content.addView(web, ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT);
        if (Build.VERSION.SDK_INT >= 30) {
            getWindow().setDecorFitsSystemWindows(false);
            content.setOnApplyWindowInsetsListener((v, in) -> {
                android.graphics.Insets b = in.getInsets(WindowInsets.Type.systemBars()
                        | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                v.setPadding(b.left, b.top, b.right, b.bottom);
                return WindowInsets.CONSUMED;
            });
        }
        setContentView(content);
        content.requestApplyInsets();
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setGeolocationEnabled(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setMediaPlaybackRequiresUserGesture(false);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                return true;
            }
            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
                Uri u = r.getUrl();
                String p = u.getPath();
                if (local(u) && p != null && p.startsWith("/") && !p.contains("..")) {
                    String ext = p.substring(p.lastIndexOf('.') + 1);
                    String mime = switch (ext) {
                        case "html" -> "text/html"; case "js" -> "application/javascript"; case "css" -> "text/css";
                        case "woff2" -> "font/woff2"; case "webp" -> "image/webp"; default -> null;
                    };
                    if (mime != null) try {
                        return new WebResourceResponse(mime, ext.equals("webp") || ext.equals("woff2") ? null : "UTF-8",
                                getAssets().open(p.substring(1)));
                    } catch (IOException ignored) { }
                }
                return new WebResourceResponse("text/plain", "UTF-8", 404, "Not found", null, null);
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (!local(Uri.parse(view.getUrl())) || imageSelection != null
                        || params.getMode() != FileChooserParams.MODE_OPEN) return false;
                Intent pick = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                        .setType("image/*").putExtra(Intent.EXTRA_MIME_TYPES,
                                new String[]{"image/png","image/jpeg","image/webp"});
                imageSelection = callback;
                try {
                    startActivityForResult(pick, 11);
                } catch (RuntimeException e) {
                    imageSelection = null;
                    callback.onReceiveValue(null);
                }
                return true;
            }
            @Override public void onPermissionRequest(PermissionRequest req) {
                if (!local(req.getOrigin()) || req.getResources().length != 1 ||
                        !PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(req.getResources()[0]) || camera != null) {
                    req.deny();
                } else if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                    req.grant(req.getResources());
                } else {
                    camera = req;
                    requestPermissions(new String[]{Manifest.permission.CAMERA}, 10);
                }
            }
            @Override public void onPermissionRequestCanceled(PermissionRequest req) {
                if (req == camera) camera = null;
            }
        });
        web.addJavascriptInterface(new Bridge(), "Driver");
        web.loadUrl("https://" + HOST + "/index.html");
    }
    @Override protected void onActivityResult(int code, int result, Intent data) {
        super.onActivityResult(code, result, data);
        if (code == AppUpdate.SOURCE_SETTINGS) {
            updates.permissionReturned();
            return;
        }
        if (code != 11 || imageSelection == null) return;
        ValueCallback<Uri[]> chosen = imageSelection;
        imageSelection = null;
        Uri image = result == RESULT_OK && data != null ? data.getData() : null;
        chosen.onReceiveValue(image != null && "content".equals(image.getScheme()) ? new Uri[]{image} : null);
    }
    @Override public void onRequestPermissionsResult(int code, String[] p, int[] grants) {
        super.onRequestPermissionsResult(code, p, grants);
        if (code == RouteLocation.PERMISSION) {
            location.permissionResult();
        } else if (code == 10 && camera != null) {
            if (grants.length > 0 && grants[0] == PackageManager.PERMISSION_GRANTED) camera.grant(camera.getResources());
            else camera.deny();
            camera = null;
        }
    }
    public final class Bridge {
        @JavascriptInterface public boolean hasSession(String profile) { return office.hasSession(profile); }
        @JavascriptInterface public String vault(String data, boolean encrypt) {
            try { return office.protect(data,"local",encrypt); }
            catch (Exception e) { return ""; }
        }
        @JavascriptInterface public void logout() {
            runOnUiThread(location::cancelActive);
            getSharedPreferences("office", MODE_PRIVATE).edit().remove("deviceV2").remove("driverProfileV2").apply();
        }
        @JavascriptInterface public int versionCode() { return updates.versionCode(); }
        @JavascriptInterface public String versionName() { return updates.versionName(); }
        @JavascriptInterface public void cancelUpdate() { runOnUiThread(updates::cancel); }
        @JavascriptInterface public void installUpdate(String release) {
            runOnUiThread(() -> updates.start(release));
        }
        @JavascriptInterface public void send(int seq, String command, String json) {
            Runnable task = () -> {
                String out;
                try {
                    out = office.call(command, new JSONObject(json)).toString();
                } catch (Exception e) {
                    boolean retryable = command.equals("route") && (e instanceof java.net.SocketTimeoutException
                            || e instanceof java.net.SocketException || e instanceof java.net.UnknownHostException);
                    out = retryable ? "{\"code\":\"ROUTE_TRANSIENT\",\"error\":\"网络不稳，请重试路线规划\"}"
                            : "{\"error\":\"暂时连不上博益后台，请检查网络后同步\"}";
                }
                final String reply = out;
                runOnUiThread(() -> {
                    if (!isDestroyed()) web.evaluateJavascript("window.onOffice(" + seq + "," + JSONObject.quote(reply) + ")", null);
                });
            };
            if ("app-update".equals(command)) updates.check(task);
            else io.execute(task);
        }
        @JavascriptInterface public void locate(int id) {
            runOnUiThread(() -> location.locate(id, camera != null));
        }
        @JavascriptInterface public void cancelLocation(int id) {
            runOnUiThread(() -> location.cancel(id));
        }
        @JavascriptInterface public String openRoute(String json) {
            if (!foreground) return "请返回派送页面再打开高德地图";
            final String uri;
            try {
                if (json == null || json.length() > 16_384) throw new IllegalArgumentException();
                JSONArray data = new JSONArray(json);
                if (data.length() < 1 || data.length() > DriverRoute.MAX_POINTS)
                    throw new IllegalArgumentException();
                DriverRoute.Point[] points = new DriverRoute.Point[data.length()];
                for (int i = 0; i < points.length; i++) {
                    JSONObject row = data.getJSONObject(i);
                    Object depot = row.opt("depot");
                    if (depot != null && !(depot instanceof Boolean)) throw new IllegalArgumentException();
                    points[i] = new DriverRoute.Point(row.get("lng"), row.get("lat"),
                            row.opt("stopNumber"), Boolean.TRUE.equals(depot));
                }
                uri = DriverRoute.uri(points);
            } catch (JSONException | IllegalArgumentException invalid) {
                return "站号或坐标有误，请重新核对本段路线";
            }
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(uri))
                        .addCategory(Intent.CATEGORY_DEFAULT).setPackage(DriverRoute.PACKAGE));
                return "";
            } catch (RuntimeException e) {
                return "无法打开高德地图，请检查是否已安装或更新高德地图";
            }
        }
        @JavascriptInterface public boolean open(String text) {
            if (text == null || text.length() > 4096) return false;
            Uri u = Uri.parse(text);
            boolean phone = text.matches("tel:[+0-9-]{3,22}");
            if (!phone) {
                if (!foreground || !"https".equals(u.getScheme()) || !"uri.amap.com".equals(u.getAuthority()))
                    return false;
                boolean marker = "/marker".equals(u.getPath());
                if (marker || "/search".equals(u.getPath())) {
                    final String place;
                    try {
                        place = DriverRoute.placeUri(marker ? u.getQueryParameter("position") : null,
                                marker ? null : u.getQueryParameter("keyword"));
                    } catch (IllegalArgumentException invalid) { return false; }
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(place))
                                .addCategory(Intent.CATEGORY_DEFAULT).setPackage(DriverRoute.PACKAGE));
                        return true;
                    } catch (android.content.ActivityNotFoundException | SecurityException unavailable) {
                        // Use the corresponding HTTPS marker/search page if AMap cannot handle the intent.
                    }
                } else if (!"/navigation".equals(u.getPath())) return false;
            }
            try {
                startActivity(new Intent(phone ? Intent.ACTION_DIAL : Intent.ACTION_VIEW, u));
                return true;
            } catch (RuntimeException e) { return false; }
        }
        @JavascriptInterface public void speak(String event) {
            String phrase = switch (event) {
                case "claim" -> "已接单";
                case "recognized" -> "已识别";
                case "arrived" -> "有货物已到齐，请查看「已接单」";
                case "partial" -> "已接单，货物还没有到齐";
                case "receipt" -> "请再拍一张回单";
                case "saved" -> "照片已保存";
                case "duplicate" -> "这票已经接单了";
                default -> "";
            };
            runOnUiThread(() -> {
                if (speechReady && !phrase.isEmpty())
                    audio.speak(phrase, "receipt".equals(event) ? TextToSpeech.QUEUE_ADD : TextToSpeech.QUEUE_FLUSH, null, "driver");
            });
        }
        @JavascriptInterface public void buzz() {
            Vibrator motor = (Vibrator)getSystemService(VIBRATOR_SERVICE);
            if (motor != null) motor.vibrate(VibrationEffect.createOneShot(85, VibrationEffect.DEFAULT_AMPLITUDE));
        }
    }
    @Override public void onBackPressed() {
        web.evaluateJavascript("typeof driverBack==='function' && driverBack()", consumed -> {
            if (!"true".equals(consumed)) moveTaskToBack(true);
        });
    }
    @Override protected void onPause() {
        foreground = false;
        updates.pause();
        location.pause();
        web.evaluateJavascript("window.stopLive && stopLive()", null);
        web.onPause();
        super.onPause();
    }
    @Override protected void onResume() {
        super.onResume();
        web.onResume();
        foreground = true;
        updates.resume();
        location.resume();
        web.evaluateJavascript("window.resumeDriver && resumeDriver()", null);
    }
    @Override protected void onStop() {
        location.cancelActive();
        super.onStop();
    }
    @Override protected void onDestroy() {
        updates.close();
        location.close();
        if (imageSelection != null) {imageSelection.onReceiveValue(null); imageSelection = null;}
        io.shutdownNow();
        speechReady = false;
        if (audio != null) { audio.shutdown(); audio = null; }
        web.removeJavascriptInterface("Driver");
        web.destroy();
        super.onDestroy();
    }
}
