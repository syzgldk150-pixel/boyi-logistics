package cn.boyi.driver;

import android.Manifest;
import android.app.Activity;
import android.content.pm.PackageManager;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import java.util.HashMap;
import java.util.Map;
import org.json.JSONObject;

/** Main-thread only. At most one foreground fix, never a cached address or a background track. */
final class RouteLocation {
    static final int PERMISSION = 12;
    interface Result { void send(int id, JSONObject data); }

    private final Activity activity;
    private final LocationManager manager;
    private final Result result;
    private final Handler main = new Handler(Looper.getMainLooper());
    private Request current;
    private boolean permissionPending;
    private boolean resumed;

    RouteLocation(Activity activity, Result result) {
        this.activity = activity;
        this.manager = activity.getSystemService(LocationManager.class);
        this.result = result;
    }

    private boolean granted(String permission) {
        return activity.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED;
    }

    private void error(int id, String code, String message) {
        Map<String, Object> reply = new HashMap<>();
        reply.put("code", code);
        reply.put("error", message);
        result.send(id, new JSONObject(reply));
    }

    void locate(int id, boolean cameraPermissionPending) {
        if (id <= 0) {
            error(id, "INVALID", "请重新发起路线规划");
            return;
        }
        if (!resumed || activity.isFinishing() || activity.isDestroyed()) {
            error(id, "CANCELLED", "请返回派送页面后重新定位");
            return;
        }
        if (current != null || permissionPending || cameraPermissionPending) {
            error(id, "BUSY", "请先完成当前的权限或定位操作");
            return;
        }
        current = new Request(id);
        main.postDelayed(current, DriverRoute.TIMEOUT_MS);
        if (granted(Manifest.permission.ACCESS_FINE_LOCATION)) {
            current.start();
            return;
        }
        try {
            permissionPending = true;
            activity.requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION}, PERMISSION);
        } catch (RuntimeException e) {
            permissionPending = false;
            current.fail("DENIED", "无法请求定位权限，请检查手机设置");
        }
    }

    void permissionResult() {
        permissionPending = false;
        if (current == null) return;
        if (!granted(Manifest.permission.ACCESS_FINE_LOCATION)) {
            if (granted(Manifest.permission.ACCESS_COARSE_LOCATION))
                current.fail("APPROXIMATE", "仅允许了大致位置，请在手机设置中允许精确位置");
            else current.fail("DENIED", "未允许定位，请在手机设置中允许使用期间的精确位置");
        } else if (resumed) current.start();
    }

    void resume() {
        resumed = true;
        if (current != null && !permissionPending && !current.listening) current.start();
    }

    void pause() {
        resumed = false;
        // Android can pause the activity while the system permission prompt is open.
        if (!permissionPending) cancelActive();
    }

    void cancel(int id) {
        if (current != null && current.id == id) cancelActive();
    }

    void cancelActive() {
        if (current != null) current.fail("CANCELLED", "已取消本次定位");
    }

    void close() {
        resumed = false;
        if (current != null) current.release();
    }

    private final class Request implements LocationListener, Runnable {
        final int id;
        final long startMs = SystemClock.elapsedRealtime();
        boolean listening;
        DriverRoute.Fix last;

        Request(int id) { this.id = id; }

        void start() {
            if (SystemClock.elapsedRealtime() - startMs >= DriverRoute.TIMEOUT_MS) {
                run();
                return;
            }
            if (!granted(Manifest.permission.ACCESS_FINE_LOCATION)) {
                fail("DENIED", "请先允许使用期间的精确位置");
                return;
            }
            try {
                if (manager == null || !manager.isProviderEnabled(LocationManager.GPS_PROVIDER)) {
                    fail("DISABLED", "手机定位未开启，请开启定位后重试");
                    return;
                }
                // Android 10 compatible. Keep listening only until the first usable satellite fix.
                // An OEM network provider may not expose its coordinate system.
                listening = true;
                manager.requestLocationUpdates(LocationManager.GPS_PROVIDER, 1000L, 0f, this, main.getLooper());
            } catch (SecurityException e) {
                fail("DENIED", "无法取得精确位置，请检查定位权限");
            } catch (RuntimeException e) {
                fail("UNAVAILABLE", "手机定位服务暂不可用，请稍后重试");
            }
        }

        @SuppressWarnings("deprecation")
        @Override public void onLocationChanged(Location fix) {
            if (current != this || !resumed) return;
            if (!granted(Manifest.permission.ACCESS_FINE_LOCATION)) {
                fail("DENIED", "精确位置权限已关闭，请重新允许后再定位");
                return;
            }
            long now = SystemClock.elapsedRealtime();
            if (now - startMs >= DriverRoute.TIMEOUT_MS) {
                run();
                return;
            }
            if (!LocationManager.GPS_PROVIDER.equals(fix.getProvider()) ||
                    (Build.VERSION.SDK_INT >= 31 ? fix.isMock() : fix.isFromMockProvider())) {
                last = DriverRoute.Fix.INVALID;
                return;
            }
            long fixTime = fix.getElapsedRealtimeNanos();
            long age = fixTime > 0 ? now - fixTime / 1_000_000 : -1;
            last = DriverRoute.checkFix(fix.getLongitude(), fix.getLatitude(),
                    fix.hasAccuracy() ? fix.getAccuracy() : 0, age);
            if (last != DriverRoute.Fix.OK) return;
            release();
            Map<String, Object> data = new HashMap<>();
            data.put("lng", fix.getLongitude());
            data.put("lat", fix.getLatitude());
            data.put("accuracy", fix.getAccuracy());
            data.put("ageMs", age);
            data.put("coordsys", "gps");
            result.send(id, new JSONObject(data));
        }

        @Override public void onProviderDisabled(String provider) {
            fail("DISABLED", "手机定位已关闭，请开启后重试");
        }

        @Override public void onProviderEnabled(String provider) {}
        @SuppressWarnings("deprecation")
        @Override public void onStatusChanged(String provider, int status, Bundle extras) {}

        @Override public void run() {
            if (last == DriverRoute.Fix.STALE) fail("STALE", "当前位置已过期，请重新定位");
            else if (last == DriverRoute.Fix.INACCURATE) fail("INACCURATE", "定位误差较大，请到室外重试");
            else if (last == DriverRoute.Fix.INVALID) fail("INVALID", "未获取到有效的当前位置，请重新定位");
            else fail("TIMEOUT", "定位超时，请到室外或信号较好的地方重试");
        }

        void fail(String code, String message) {
            if (current != this) return;
            release();
            error(id, code, message);
        }

        void release() {
            current = null;
            main.removeCallbacks(this);
            if (listening) {
                listening = false;
                try { manager.removeUpdates(this); }
                catch (RuntimeException ignored) { /* The service or permission was withdrawn. */ }
            }
        }
    }
}
