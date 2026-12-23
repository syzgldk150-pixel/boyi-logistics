package cn.boyi.driver;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import java.io.File;
import java.io.FileNotFoundException;
import java.util.ArrayList;
import java.util.List;

/** Only a verified APK in this private directory may be handed to the system installer. */
public final class UpdateProvider extends ContentProvider {
    static File directory(Context context) {
        return new File(context.getCacheDir(), "driver-updates");
    }

    static Uri uri(Context context, String name) {
        return new Uri.Builder().scheme("content").authority(context.getPackageName()+".update")
                .appendPath(name).build();
    }

    private File resolve(Uri uri) {
        String name = uri.getLastPathSegment();
        if (name==null || !name.matches("[0-9a-f]{64}\\.apk") || !uri.equals(uri(getContext(),name)))
            throw new IllegalArgumentException("Invalid update URI");
        return new File(directory(getContext()), name);
    }

    @Override public boolean onCreate() { return true; }
    @Override public String getType(Uri uri) { resolve(uri); return UpdatePackage.MIME; }

    @Override public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        if (!"r".equals(mode)) throw new FileNotFoundException("Read only");
        return ParcelFileDescriptor.open(resolve(uri), ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override public Cursor query(Uri uri, String[] projection, String selection, String[] args, String sort) {
        File apk = resolve(uri);
        String[] fields = {OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE};
        List<String> columns = new ArrayList<>();
        List<Object> values = new ArrayList<>();
        for (String key : projection == null ? fields : projection) {
            if (OpenableColumns.DISPLAY_NAME.equals(key)) {
                columns.add(key);
                values.add("BoyiDriver.apk");
            } else if (OpenableColumns.SIZE.equals(key)) {
                columns.add(key);
                values.add(apk.length());
            }
        }
        MatrixCursor result = new MatrixCursor(columns.toArray(new String[0]));
        if (apk.isFile()) result.addRow(values);
        return result;
    }
    @Override public Uri insert(Uri uri, ContentValues values) { throw new UnsupportedOperationException(); }
    @Override public int delete(Uri uri, String selection, String[] args) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri uri, ContentValues values, String selection, String[] args) {
        throw new UnsupportedOperationException();
    }
}
