package dev.caronte;

import android.view.Surface;

/**
 * Puerta única hacia libcaronte_android.so (C11).
 *
 * Decisión de proyecto: mantener solo tipos primitivos en las firmas JNI evita
 * asignaciones de objetos en ART durante la entrada o el renderizado.
 */
final class CaronteNative {
    static {
        System.loadLibrary("caronte_android");
    }

    private CaronteNative() {
    }

    static native long nativeCreate();

    static native void nativeDestroy(long handle);

    static native boolean nativeSurfaceChanged(long handle, Surface surface, int width, int height);

    static native void nativeSurfaceDestroyed(long handle);

    static native boolean nativeRenderFrame(long handle);

    static native void nativeSetInput(
            long handle,
            int buttonsMask,
            short circleX,
            short circleY,
            boolean touching,
            int touchX,
            int touchY
    );

    static native String nativeGetRendererInfo(long handle);
}
