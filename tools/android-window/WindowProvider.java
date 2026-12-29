package dev.luchtar.window;

import android.accessibilityservice.AccessibilityService;
import android.app.KeyguardManager;
import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.Rect;
import android.graphics.Region;
import android.hardware.HardwareBuffer;
import android.net.Uri;
import android.os.Binder;
import android.os.ParcelFileDescriptor;
import android.os.PowerManager;
import android.os.SystemClock;
import android.view.Display;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.regex.Pattern;

/** One read over ADB. No launcher, background recording, input injection or files. */
public final class WindowProvider extends ContentProvider {
    private final AtomicBoolean busy = new AtomicBoolean();
    private static final Pattern SENSITIVE = Pattern.compile(
        "(?i)password|passcode|contraseña|confirmar (el )?(pago|compra)|confirm (payment|purchase)"
        + "|card number|número de tarjeta|código de verificación|verification code|biometric|huella digital");

    @Override public boolean onCreate() { return true; }

    @Override public ParcelFileDescriptor openFile(Uri uri, String mode) throws java.io.FileNotFoundException {
        List<String> args = uri.getPathSegments();
        if (Binder.getCallingUid() != 2000 || !"r".equals(mode) || args.size() < 2
                || !args.get(1).matches("[A-Za-z][A-Za-z0-9_]*(\\.[A-Za-z][A-Za-z0-9_]*)+")
                || !busy.compareAndSet(false, true)) throw new java.io.FileNotFoundException();
        try {
            return openPipeHelper(uri, "application/octet-stream", null, args, (fd, u, mime, opts, request) -> {
                // Lose the caller identity before requesting accessibility data.
                long identity = Binder.clearCallingIdentity();
                try (ParcelFileDescriptor.AutoCloseOutputStream out = new ParcelFileDescriptor.AutoCloseOutputStream(fd)) {
                    byte[] response;
                    try {
                        if (request.size() == 2 && request.get(0).equals("live")) {
                            response = LiveWindow.start(request.get(1));
                        } else {
                            response = capture(request, false);
                        }
                    } catch (Denied denied) {
                        response = ascii("ANDROID_" + denied.getMessage());
                    } catch (Exception failed) {
                        response = ascii("ANDROID_WINDOW_UNAVAILABLE");
                    }
                    out.write(response);
                } catch (IOException ignored) {
                    // The ADB client went away. Nothing is queued for the next call.
                } finally {
                    Binder.restoreCallingIdentity(identity);
                    busy.set(false);
                }
            });
        } catch (RuntimeException | java.io.FileNotFoundException failed) {
            busy.set(false);
            throw failed;
        }
    }

    static final class Denied extends Exception {
        Denied(String reason) { super(reason); }
    }

    private static byte[] ascii(String text) { return text.getBytes(StandardCharsets.US_ASCII); }

    private static void inspect(AccessibilityNodeInfo root, boolean text) throws Denied {
        ArrayDeque<AccessibilityNodeInfo> nodes = new ArrayDeque<>();
        nodes.add(root);
        int count = 0;
        boolean editor = false;
        while (!nodes.isEmpty()) {
            AccessibilityNodeInfo node = nodes.remove();
            if (++count + nodes.size() + node.getChildCount() > 512) throw new Denied("WINDOW_COMPLEX");
            if (node.isVisibleToUser()) {
                if (node.isPassword() || node.isAccessibilityDataSensitive()
                        || sensitive(node.getText()) || sensitive(node.getContentDescription()))
                    throw new Denied("SENSITIVE");
                if (node.isFocused() && node.isEditable() && node.isEnabled()) editor = true;
            }
            for (int i = 0; i < node.getChildCount(); i++) {
                AccessibilityNodeInfo child = node.getChild(i);
                if (child != null) nodes.add(child);
            }
        }
        if (text && !editor) throw new Denied("EDITOR_REQUIRED");
    }

    private static boolean sensitive(CharSequence value) {
        return value != null && SENSITIVE.matcher(value).find();
    }

    private static String check(WindowService service, List<String> args, Rect bounds) throws Denied {
        if (service == null || WindowService.active != service) throw new Denied("ACCESSIBILITY_DISABLED");
        if (!service.getSystemService(PowerManager.class).isInteractive()
                || service.getSystemService(KeyguardManager.class).isKeyguardLocked()) throw new Denied("LOCKED");
        AccessibilityNodeInfo root = service.getRootInActiveWindow();
        if (root == null || !args.get(1).contentEquals(String.valueOf(root.getPackageName())))
            throw new Denied("FOCUS");
        AccessibilityWindowInfo app = root.getWindow();
        if (app == null || app.getType() != AccessibilityWindowInfo.TYPE_APPLICATION || !app.isActive()
                || !app.isFocused() || app.isInPictureInPictureMode() || app.getDisplayId() != Display.DEFAULT_DISPLAY)
            throw new Denied("WINDOW");
        app.getBoundsInScreen(bounds);
        if (bounds.isEmpty() || bounds.left < 0 || bounds.top < 0) throw new Denied("WINDOW");
        boolean found = false;
        boolean text = args.get(0).equals("text");
        Region region = new Region();
        app.getRegionInScreen(region);
        for (AccessibilityWindowInfo w : service.getWindows()) {
            if (w.getId() == app.getId()) { found = true; continue; }
            if (w.getLayer() <= app.getLayer()) continue;
            Rect other = new Rect();
            w.getBoundsInScreen(other);
            if (!Rect.intersects(bounds, other)) continue;
            // The screenshot is of the app layer. Never inject through a system bar or keyboard.
            if (w.getType() == AccessibilityWindowInfo.TYPE_SYSTEM &&
                    (other.height() <= bounds.height()/12 || other.width() <= bounds.width()/12)
                    && (other.top <= bounds.top || other.bottom >= bounds.bottom ||
                        other.left <= bounds.left || other.right >= bounds.right)) {
                region.op(other, Region.Op.DIFFERENCE);
            } else if (w.getType() == AccessibilityWindowInfo.TYPE_INPUT_METHOD) {
                region.op(other, Region.Op.DIFFERENCE);
            } else throw new Denied("OVERLAY");
        }
        if (!found) throw new Denied("WINDOW");
        inspect(root, text);
        if (args.get(0).equals("touch")) {
            if (args.size() != 6) throw new Denied("INPUT");
            int x = Integer.parseInt(args.get(2)), y = Integer.parseInt(args.get(3));
            int dx = Integer.parseInt(args.get(4)) - x, dy = Integer.parseInt(args.get(5)) - y;
            int steps = Math.max(1, Math.max(Math.abs(dx), Math.abs(dy)));
            if (steps > 16384) throw new Denied("INPUT");
            for (int i = 0; i <= steps; i++)
                if (!region.contains(x + dx*i/steps, y + dy*i/steps)) throw new Denied("OVERLAY");
        } else if (!(text || args.get(0).equals("frame")) || args.size() != 2) throw new Denied("INPUT");
        return app.getId() + " " + bounds.left + " " + bounds.top + " " + bounds.width() + " " + bounds.height();
    }

    private static long nextCapture;

    static synchronized byte[] capture(List<String> args, boolean live) throws Exception {
        // The secure-window check on a touch also consumes one screenshot request.
        long wait = nextCapture - SystemClock.uptimeMillis();
        if (wait > 0) SystemClock.sleep(wait);
        WindowService service = WindowService.active;
        Rect bounds = new Rect();
        String window = check(service, args, bounds);
        CompletableFuture<Bitmap> result = new CompletableFuture<>();
        int id = Integer.parseInt(window.split(" ")[0]);
        service.takeScreenshotOfWindow(id, Runnable::run, new AccessibilityService.TakeScreenshotCallback() {
            @Override public void onSuccess(AccessibilityService.ScreenshotResult shot) {
                try (HardwareBuffer buffer = shot.getHardwareBuffer()) {
                    Bitmap image = Bitmap.wrapHardwareBuffer(buffer, shot.getColorSpace());
                    if (image == null || !result.complete(image)) {
                        if (image != null) image.recycle();
                        result.completeExceptionally(new Denied("WINDOW"));
                    }
                } catch (RuntimeException failed) {
                    result.completeExceptionally(new Denied("WINDOW"));
                }
            }
            @Override public void onFailure(int error) {
                String reason = error == AccessibilityService.ERROR_TAKE_SCREENSHOT_SECURE_WINDOW ? "SECURE"
                    : error == AccessibilityService.ERROR_TAKE_SCREENSHOT_INTERVAL_TIME_SHORT ? "RATE_LIMIT" : "WINDOW";
                result.completeExceptionally(new Denied(reason));
            }
        });
        nextCapture = SystemClock.uptimeMillis() + 340;
        Bitmap hardware;
        try {
            hardware = result.get(3, TimeUnit.SECONDS);
        } catch (java.util.concurrent.ExecutionException failure) {
            if (failure.getCause() instanceof Denied) throw (Denied) failure.getCause();
            throw failure;
        } finally {
            result.cancel(false);
        }
        try {
            if (hardware.getWidth() != bounds.width() || hardware.getHeight() != bounds.height()
                    || (long)bounds.width()*bounds.height() > 16000000) throw new Denied("WINDOW_SIZE");
            ByteArrayOutputStream reply = new ByteArrayOutputStream();
            boolean frame = args.get(0).equals("frame");
            if (live && frame) {
                LiveWindow.writePixels(hardware, window, reply);
            } else {
                reply.write(ascii("OK " + window + "\n"));
                if (frame) reply.write(encode(hardware));
            }
            if (!check(service, args, new Rect()).equals(window)) throw new Denied("WINDOW_CHANGED");
            return reply.toByteArray();
        } finally {
            hardware.recycle();
        }
    }

    private static byte[] encode(Bitmap hardware) throws IOException, Denied {
        Bitmap source = hardware.copy(Bitmap.Config.ARGB_8888, false);
        try {
            int side = Math.max(source.getWidth(), source.getHeight());
            for (int size = Math.min(960, side); size >= 180; size = size*3/4) {
                Bitmap sample = Bitmap.createScaledBitmap(source, source.getWidth()*size/side,
                                                          source.getHeight()*size/side, true);
                ByteArrayOutputStream png = new ByteArrayOutputStream();
                boolean ok = sample.compress(Bitmap.CompressFormat.PNG, 100, png);
                if (sample != source) sample.recycle();
                if (ok && png.size() <= 128*1024) return png.toByteArray();
            }
            throw new Denied("PNG_SIZE");
        } finally {
            source.recycle();
        }
    }

    @Override public Cursor query(Uri u, String[] p, String s, String[] a, String o) { return null; }
    @Override public String getType(Uri u) { return null; }
    @Override public Uri insert(Uri u, ContentValues v) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri u, ContentValues v, String s, String[] a) { throw new UnsupportedOperationException(); }
    @Override public int delete(Uri u, String s, String[] a) { throw new UnsupportedOperationException(); }
}
