package dev.luchtar.window;

import android.graphics.Bitmap;
import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.os.SystemClock;
import android.system.Os;
import android.system.OsConstants;
import android.system.StructPollfd;

import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;

/** One short-lived connection from adbd. Only the dispatcher can send an input. */
final class LiveWindow {
    private static final AtomicBoolean active = new AtomicBoolean();

    private LiveWindow() {}

    static byte[] start(String app) throws Exception {
        if (!active.compareAndSet(false, true)) throw new WindowProvider.Denied("BUSY");
        String address = "luchtar-" + UUID.randomUUID().toString().replace("-", "");
        try {
            LocalServerSocket server = new LocalServerSocket(address);
            new Thread(() -> serve(server, app), "Luchtar QA").start();
            return address.getBytes(StandardCharsets.US_ASCII);
        } catch (Exception failure) {
            active.set(false);
            throw failure;
        }
    }

    private static void serve(LocalServerSocket server, String app) {
        try (LocalServerSocket listener = server) {
            StructPollfd pending = new StructPollfd();
            pending.fd = listener.getFileDescriptor();
            pending.events = (short) OsConstants.POLLIN;
            if (Os.poll(new StructPollfd[]{pending}, 5000) != 1) return;
            try (LocalSocket client = listener.accept()) {
                if (client.getPeerCredentials().getUid() != 2000) return;
                client.setSoTimeout(6000);
                respond(client, app);
            }
        } catch (Exception closed) {
            // Timeout, lost USB transport or peer hangup ends the session.
        } finally {
            active.set(false);
        }
    }

    private static void respond(LocalSocket client, String app) throws Exception {
        DataInputStream in = new DataInputStream(client.getInputStream());
        DataOutputStream out = new DataOutputStream(client.getOutputStream());
        long expires = SystemClock.uptimeMillis() + 180000;
        while (true) {
            int request = in.read();
            if (request < 0) return;
            String[] args;
            if (request == 'F') {
                args = new String[]{"frame", app};
            } else if (request == 'T') {
                String x = Integer.toString(in.readUnsignedShort());
                String y = Integer.toString(in.readUnsignedShort());
                args = new String[]{"touch", app, x, y, x, y};
            } else return;
            if (SystemClock.uptimeMillis() >= expires) return;
            try {
                byte[] reply = WindowProvider.capture(Arrays.asList(args), true);
                out.writeInt(reply.length);
                out.write(reply);
                out.flush();
            } catch (WindowProvider.Denied denied) {
                byte[] error = ("ANDROID_" + denied.getMessage()).getBytes(StandardCharsets.US_ASCII);
                out.writeInt(error.length);
                out.write(error);
                out.flush();
                return;
            }
        }
    }

    /** Small RGB565 frame, packed big-endian without row padding. */
    static void writePixels(Bitmap hardware, String window, ByteArrayOutputStream out) throws IOException {
        int w = hardware.getWidth(), h = hardware.getHeight();
        double scale = Math.min(1.0, Math.min(400.0 / Math.max(w, h), Math.sqrt(64000.0 / (w * h))));
        int width = Math.max(1, (int) (w * scale));
        int height = Math.max(1, (int) (h * scale));
        Bitmap source = hardware.copy(Bitmap.Config.ARGB_8888, false);
        try {
            Bitmap sample = Bitmap.createScaledBitmap(source, width, height, true);
            int[] pixels = new int[width * height];
            sample.getPixels(pixels, 0, width, 0, 0, width, height);
            if (sample != source) sample.recycle();
            out.write(("OK " + window + " " + width + " " + height + "\n").getBytes(StandardCharsets.US_ASCII));
            byte[] data = new byte[2 * pixels.length];
            int i = 0;
            for (int rgb : pixels) {
                int packed = ((rgb >> 8) & 0xf800) | ((rgb >> 5) & 0x07e0) | ((rgb >> 3) & 0x1f);
                data[i++] = (byte) (packed >> 8);
                data[i++] = (byte) packed;
            }
            out.write(data);
        } finally {
            source.recycle();
        }
    }
}
