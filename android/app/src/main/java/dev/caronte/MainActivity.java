package dev.caronte;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * Cáscara Android mínima en Java plano (cero Kotlin, cero AndroidX/Compose).
 *
 * Decisión de proyecto: gestionar únicamente la carpeta externa de paquetes
 * vía Storage Access Framework (SAF) y entregar el SurfaceView al motor C11
 * mantiene el uso de RAM al mínimo en consolas portátiles Android.
 */
public final class MainActivity extends Activity implements SurfaceHolder.Callback {
    private static final int REQ_PICK_PACKAGES_DIR = 1001;
    private static final String PREFS_NAME = "caronte_prefs";
    private static final String KEY_PACKAGES_URI = "packages_tree_uri";

    private long nativeHandle = 0L;
    private TextView statusText;
    private String packagesUriText = "Sin carpeta elegida";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        SharedPreferences prefs = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
        String savedUri = prefs.getString(KEY_PACKAGES_URI, null);
        if (savedUri != null && !savedUri.isEmpty()) {
            packagesUriText = savedUri;
        }

        nativeHandle = CaronteNative.nativeCreate();

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.BLACK);

        LinearLayout topBar = new LinearLayout(this);
        topBar.setOrientation(LinearLayout.HORIZONTAL);
        topBar.setBackgroundColor(Color.rgb(24, 24, 28));
        topBar.setPadding(16, 12, 16, 12);

        Button pickDirBtn = new Button(this);
        pickDirBtn.setText("Carpeta de paquetes");
        pickDirBtn.setOnClickListener(v -> openPackagesDirectoryPicker());

        statusText = new TextView(this);
        statusText.setTextColor(Color.WHITE);
        statusText.setPadding(16, 0, 0, 0);
        statusText.setTextSize(12f);

        topBar.addView(pickDirBtn);
        topBar.addView(
                statusText,
                new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        );

        SurfaceView surfaceView = new SurfaceView(this);
        surfaceView.getHolder().addCallback(this);

        root.addView(
                topBar,
                new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.WRAP_CONTENT
                )
        );
        root.addView(
                surfaceView,
                new LinearLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        0,
                        1f
                )
        );

        setContentView(root);
        refreshStatus();
    }

    private void openPackagesDirectoryPicker() {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
        intent.addFlags(
                Intent.FLAG_GRANT_READ_URI_PERMISSION
                        | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                        | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
        );
        startActivityForResult(intent, REQ_PICK_PACKAGES_DIR);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_PICK_PACKAGES_DIR && resultCode == RESULT_OK && data != null) {
            Uri treeUri = data.getData();
            if (treeUri != null) {
                int flags = data.getFlags()
                        & (Intent.FLAG_GRANT_READ_URI_PERMISSION
                        | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
                try {
                    getContentResolver().takePersistableUriPermission(treeUri, flags);
                } catch (SecurityException ignored) {
                    // Algunos proveedores SAF solo conceden acceso temporal.
                }
                packagesUriText = treeUri.toString();
                getSharedPreferences(PREFS_NAME, MODE_PRIVATE)
                        .edit()
                        .putString(KEY_PACKAGES_URI, packagesUriText)
                        .apply();
                refreshStatus();
            }
        }
    }

    private void refreshStatus() {
        String gpu = (nativeHandle != 0L)
                ? CaronteNative.nativeGetRendererInfo(nativeHandle)
                : "Motor nativo no inicializado";
        statusText.setText("GPU: " + gpu + "\nPaquetes: " + packagesUriText);
    }

    @Override
    public void surfaceCreated(SurfaceHolder holder) {
        // La inicialización EGL se hace en surfaceChanged cuando ya hay dimensiones válidas.
    }

    @Override
    public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {
        if (nativeHandle != 0L) {
            CaronteNative.nativeSurfaceChanged(nativeHandle, holder.getSurface(), width, height);
            CaronteNative.nativeRenderFrame(nativeHandle);
            refreshStatus();
        }
    }

    @Override
    public void surfaceDestroyed(SurfaceHolder holder) {
        if (nativeHandle != 0L) {
            CaronteNative.nativeSurfaceDestroyed(nativeHandle);
        }
    }

    @Override
    protected void onDestroy() {
        if (nativeHandle != 0L) {
            CaronteNative.nativeDestroy(nativeHandle);
            nativeHandle = 0L;
        }
        super.onDestroy();
    }
}
