package dev.luchtar.window;

import android.app.Activity;
import android.content.Intent;
import android.media.projection.MediaProjectionManager;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.ParcelFileDescriptor;
import android.os.SystemClock;
import android.widget.TextView;

import java.io.IOException;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

/** One visible consent request. The device never saves a reusable projection token. */
public final class CaptureActivity extends Activity {
    static final AtomicReference<Session> pending = new AtomicReference<>();
    private Session session;

    static final class Session {
        final String id, target;
        final int seconds;
        final long deadline = SystemClock.elapsedRealtime() + 60000;
        final AtomicBoolean connected = new AtomicBoolean();
        volatile boolean recording;
        volatile String error;
        private RandomAccessFile clip;
        private String header;

        Session(String id, String target, int seconds) {
            this.id = id;
            this.target = target;
            this.seconds = seconds;
        }

        synchronized void complete(RandomAccessFile file, String metadata) throws IOException {
            if (error != null || !connected.get()) throw new IOException();
            clip = file;
            header = metadata;
        }

        synchronized void close(String reason) {
            if (error == null) error = reason;
            pending.compareAndSet(this, null);
            if (clip != null) {
                try { clip.close(); } catch (IOException ignored) {}
                clip = null;
            }
        }

        void send(OutputStream output) throws IOException, InterruptedException {
            while (true) {
                synchronized (this) {
                    if (error != null) {
                        line(output, error);
                        return;
                    }
                    if (clip != null) break;
                }
                if (SystemClock.elapsedRealtime() > deadline + (recording ? seconds * 1000L + 10000 : 0))
                    throw new IOException();
                line(output, recording ? "RECORDING" : "WAIT");
                Thread.sleep(500);
            }
            line(output, header);
            clip.seek(0);
            byte[] buffer = new byte[65536];
            int count;
            while ((count = clip.read(buffer)) != -1) output.write(buffer, 0, count);
        }
    }

    private static void line(OutputStream output, String message) throws IOException {
        output.write((message + "\n").getBytes(StandardCharsets.US_ASCII));
        output.flush();
    }

    static void writeClip(ParcelFileDescriptor fd, Uri uri, String mime, Bundle options, String id) {
        try (OutputStream output = new ParcelFileDescriptor.AutoCloseOutputStream(fd)) {
            Session current = pending.get();
            if (current == null || !current.id.equals(id) || !current.connected.compareAndSet(false, true)) {
                line(output, "ANDROID_RECORD_UNAVAILABLE");
                return;
            }
            try {
                current.send(output);
            } finally {
                current.close("ANDROID_RECORD_DISCONNECTED");
            }
        } catch (IOException | InterruptedException ignored) {
            // Closing the reader cancels the session, including an unanswered prompt.
        }
    }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        Intent request = getIntent();
        String id = request.getStringExtra("session");
        String target = request.getStringExtra("target");
        int seconds = request.getIntExtra("seconds", 0);
        if (id == null || !id.matches("[a-f0-9]{32}") || target == null
                || !target.matches("[A-Za-z][A-Za-z0-9_]*(\\.[A-Za-z][A-Za-z0-9_]*)+")
                || seconds < 5 || seconds > 120) {
            finish();
            return;
        }
        if (state != null) {
            session = pending.get();
            if (session == null || !session.id.equals(id)) finish();
            return;
        }
        session = new Session(id, target, seconds);
        if (!pending.compareAndSet(null, session)) {
            finish();
            return;
        }
        TextView instructions = new TextView(this);
        instructions.setPadding(48, 120, 48, 48);
        instructions.setText("Luchtar QA\n\nComparte solo " + target + " durante " + seconds
                + " s. No compartas la pantalla completa. Sin audio. Evita datos privados.");
        setContentView(instructions);
        Session started = session;
        new Handler(getMainLooper()).postDelayed(() -> {
            if (pending.get() == started && !started.recording)
                started.close("ANDROID_RECORD_TIMEOUT");
        }, 60000);
        startActivityForResult(getSystemService(MediaProjectionManager.class).createScreenCaptureIntent(), 1);
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (session != null && session == pending.get()) {
            if (result == RESULT_OK && data != null) {
                startForegroundService(new Intent(this, CaptureService.class)
                        .putExtra("session", session.id).putExtra("consent", data));
            } else {
                session.close("ANDROID_CONSENT_DENIED");
            }
        }
        finish();
    }
}
