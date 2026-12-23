package cn.boyi.driver;

import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.storage.StorageManager;
import android.provider.Settings;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.SocketTimeoutException;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONObject;

/** One foreground, user-initiated installation at a time. Never accept a URL from the web page. */
final class AppUpdate {
    static final int SOURCE_SETTINGS = 12;
    interface Listener { void status(String status, int percent, String message); }

    private final Activity activity;
    private final Office office;
    private final Listener listener;
    private final PackageInfo installed;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private boolean active, foreground, settingsOpen, prompted;
    private File verified;
    private Future<?> task;
    private int attempt;
    private volatile HttpsURLConnection transfer;

    AppUpdate(Activity activity, Office office, Listener listener) {
        this.activity = activity;
        this.office = office;
        this.listener = listener;
        try {
            installed = activity.getPackageManager().getPackageInfo(activity.getPackageName(),
                    PackageManager.GET_SIGNING_CERTIFICATES);
        } catch (PackageManager.NameNotFoundException e) {
            throw new IllegalStateException(e);
        }
    }

    String versionName() { return installed.versionName; }
    int versionCode() { return (int)installed.getLongVersionCode(); }
    void check(Runnable task) { if (!worker.isShutdown()) worker.execute(task); }

    void start(String json) {
        if (active || worker.isShutdown()) return;
        if (!foreground) {
            listener.status("error",0,"请返回博益派送后再更新");
            return;
        }
        active = true;
        listener.status("downloading",0,"正在下载安装包");
        int id = ++attempt;
        task = worker.submit(() -> download(id,json));
    }

    // A late completion from a cancelled download must not open the installer or alter a retry.
    void cancel() {
        if (!active || verified != null) return;
        attempt++;
        active = false;
        task.cancel(true);
        disconnect();
        listener.status("cancelled",0,"已取消下载");
    }

    private void disconnect() {
        HttpsURLConnection conn = transfer;
        if (conn!=null) new Thread(conn::disconnect,"driver-update-cancel").start();
    }

    private void fail(int id, String error) {
        activity.runOnUiThread(() -> {
            if (worker.isShutdown() || id!=attempt) return;
            active = false;
            verified = null;
            prompted = false;
            settingsOpen = false;
            listener.status("error",0,error);
        });
    }

    private void progress(int id, int percent) {
        activity.runOnUiThread(() -> {
            if (!worker.isShutdown() && id==attempt && active)
                listener.status("downloading",percent,percent==100?"正在校验安装包":"正在下载安装包");
        });
    }

    private boolean matches(File file, UpdatePackage release) {
        PackageInfo apk = activity.getPackageManager().getPackageArchiveInfo(file.getPath(),
                PackageManager.GET_SIGNING_CERTIFICATES);
        return apk != null && apk.signingInfo != null && installed.signingInfo != null
                && release.matches(installed.packageName,apk.packageName,apk.getLongVersionCode(),apk.versionName,
                    installed.signingInfo.getApkContentsSigners(),apk.signingInfo.getApkContentsSigners());
    }

    private void download(int id, String json) {
        File tmp = null;
        try {
            JSONObject data = new JSONObject(json);
            UpdatePackage release = new UpdatePackage(installed.packageName,installed.getLongVersionCode(),
                    data.getString("packageName"),Math.toIntExact(data.getLong("versionCode")),
                    data.getString("versionName"),Math.toIntExact(data.getLong("size")),data.getString("sha256"));
            File directory = UpdateProvider.directory(activity);
            Files.createDirectories(directory.toPath());
            // Keep only this update. Never touch the session or the driver's offline photo store.
            File[] old = directory.listFiles();
            if (old!=null) for (File f : old)
                if (f.getName().matches("[0-9a-f]{64}\\.apk|update-[0-9]+\\.part")) f.delete();
            StorageManager storage = activity.getSystemService(StorageManager.class);
            if (storage.getAllocatableBytes(storage.getUuidForPath(directory)) < 2L * release.size) {
                fail(id,"手机空间不足，清理空间后再试");
                return;
            }
            tmp = File.createTempFile("update-", ".part", directory);
            HttpsURLConnection conn = office.download(release.code,release.digest);
            transfer = conn;
            if (Thread.currentThread().isInterrupted()) return;
            int status = conn.getResponseCode();
            if (status!=200) {
                fail(id,status==409?"发布版本已变化，请重新检查更新":status==401?
                        "登录已失效，请同步后重新登录":"下载失败，请稍后重试");
                return;
            }
            if (!UpdatePackage.MIME.equalsIgnoreCase(conn.getContentType())) {
                fail(id,"安装包格式不正确，请重新检查更新");
                return;
            }
            try (InputStream in=conn.getInputStream(); FileOutputStream out=new FileOutputStream(tmp)) {
                release.copy(in,out,conn.getContentLengthLong(),percent -> progress(id,percent));
                out.getFD().sync();
            }
            if (Thread.currentThread().isInterrupted()) return;
            progress(id,100);
            // Android's archive parser expects an .apk extension. Verify before granting any URI.
            File apk = new File(directory,release.digest+".apk");
            Files.move(tmp.toPath(),apk.toPath(),StandardCopyOption.ATOMIC_MOVE);
            if (!matches(apk,release)) {
                apk.delete();
                fail(id,"安装包版本或签名不一致，已停止安装，请联系办公室");
                return;
            }
            activity.runOnUiThread(() -> {
                if (worker.isShutdown() || id!=attempt) return;
                verified = apk;
                advance();
            });
        } catch (SocketTimeoutException e) {
            fail(id,"下载超时，请检查网络后重试");
        } catch (Exception e) {
            fail(id,"下载中断或安装包校验失败，请检查网络后重试");
        } finally {
            HttpsURLConnection conn = transfer;
            if (conn!=null) conn.disconnect();
            transfer = null;
            if (tmp!=null) tmp.delete();
        }
    }

    void permissionReturned() {
        settingsOpen = false;
        advance();
    }
    void resume() { foreground = true; advance(); }
    void pause() { foreground = false; }

    private void advance() {
        if (!foreground || verified==null || settingsOpen || worker.isShutdown()) return;
        if (!verified.isFile()) {
            fail(attempt,"安装包已清理，请重新下载");
            return;
        }
        try {
            if (!activity.getPackageManager().canRequestPackageInstalls()) {
                if (prompted) {
                    fail(attempt,"未允许博益派送安装应用，可稍后重试");
                    return;
                }
                settingsOpen = prompted = true;
                listener.status("permission",100,"请开启「允许来自此来源的应用」，然后返回");
                activity.startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:"+installed.packageName)), SOURCE_SETTINGS);
                return;
            }
            Uri uri = UpdateProvider.uri(activity,verified.getName());
            Intent install = new Intent(Intent.ACTION_VIEW).setDataAndType(uri, UpdatePackage.MIME)
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            activity.startActivity(install);
            verified = null;
            active = prompted = false;
            listener.status("installing",100,"请在系统界面确认安装");
        } catch (RuntimeException e) {
            fail(attempt,"无法打开系统安装界面，请检查手机的安装权限");
        }
    }

    void close() {
        worker.shutdownNow();
        disconnect();
    }
}
