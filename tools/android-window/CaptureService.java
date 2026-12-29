package dev.luchtar.window;

import android.app.Activity;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.graphics.Rect;
import android.hardware.display.DisplayManager;
import android.hardware.display.VirtualDisplay;
import android.media.MediaMetadataRetriever;
import android.media.MediaRecorder;
import android.media.projection.MediaProjection;
import android.media.projection.MediaProjectionManager;
import android.os.Handler;
import android.os.IBinder;
import android.os.SystemClock;
import android.view.WindowManager;

import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;

/** One silent clip. A closed reader, lost focus or revoked projection discards it. */
public final class CaptureService extends Service {
    private CaptureActivity.Session session;
    private volatile boolean stopped;

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (session != null) return START_NOT_STICKY;
        session = CaptureActivity.pending.get();
        if (session == null || !session.id.equals(intent.getStringExtra("session"))) {
            stopSelf();
            return START_NOT_STICKY;
        }
        getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel("qa", "Sesión de QA", NotificationManager.IMPORTANCE_LOW));
        Notification note = new Notification.Builder(this, "qa")
                .setContentTitle("Luchtar QA · Grabación sin audio")
                .setContentText(session.target + " · " + session.seconds + " s")
                .setSmallIcon(android.R.drawable.presence_video_online).setOngoing(true).build();
        startForeground(1, note, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION);
        Intent consent = intent.getParcelableExtra("consent", Intent.class);
        new Thread(() -> capture(consent), "LuchtarQA").start();
        return START_NOT_STICKY;
    }

    @Override public void onDestroy() {
        stopped = true;
        super.onDestroy();
    }

    private boolean active() {
        return !stopped && session.error == null && CaptureActivity.pending.get() == session;
    }

    private void capture(Intent consent) {
        MediaProjection projection = null;
        RandomAccessFile file = null;
        try {
            projection = getSystemService(MediaProjectionManager.class)
                    .getMediaProjection(Activity.RESULT_OK, consent);
            projection.registerCallback(new MediaProjection.Callback() {
                @Override public void onStop() { stopped = true; }
            }, new Handler(getMainLooper()));
            // The Android chooser briefly owns focus as the selected app returns.
            long until = Math.min(session.deadline, SystemClock.elapsedRealtime() + 10000);
            while (active() && (!session.connected.get() || !WindowProvider.canRecord(session.target))) {
                if (SystemClock.elapsedRealtime() >= until) throw new IOException();
                Thread.sleep(150);
            }
            if (!active()) throw new IOException();
            File path = File.createTempFile("clip", ".mp4", getCacheDir());
            file = new RandomAccessFile(path, "rw");
            // MediaRecorder needs a seekable descriptor, not a persistent file.
            if (!path.delete()) throw new IOException();
            String header = encode(projection, file);
            if (!active()) throw new IOException();
            session.complete(file, header);
            file = null;  // The connected reader owns the descriptor.
        } catch (Exception failed) {
            session.close("ANDROID_RECORD_INTERRUPTED");
        } finally {
            if (file != null) {
                try { file.close(); } catch (IOException ignored) {}
            }
            if (projection != null) projection.stop();
            stopSelf();
        }
    }

    private String encode(MediaProjection projection, RandomAccessFile file) throws Exception {
        Rect screen = getSystemService(WindowManager.class).getMaximumWindowMetrics().getBounds();
        double scale = Math.min(1.0, 1280.0 / Math.max(screen.width(), screen.height()));
        int width = ((int)(screen.width() * scale)) & ~15;
        int height = ((int)(screen.height() * scale)) & ~15;
        long epoch, elapsed;
        MediaRecorder recorder = new MediaRecorder(this);
        try {
            recorder.setVideoSource(MediaRecorder.VideoSource.SURFACE);
            recorder.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4);
            recorder.setVideoEncoder(MediaRecorder.VideoEncoder.H264);
            recorder.setVideoSize(width, height);
            recorder.setVideoFrameRate(30);
            recorder.setVideoEncodingBitRate(3000000);
            recorder.setMaxFileSize(60L * 1024 * 1024);
            recorder.setOutputFile(file.getFD());
            recorder.prepare();
            VirtualDisplay display = projection.createVirtualDisplay("Luchtar QA", width, height,
                    getResources().getDisplayMetrics().densityDpi, DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
                    recorder.getSurface(), null, null);
            if (display == null) throw new IOException();
            try {
                if (!active() || !WindowProvider.canRecord(session.target)) throw new IOException();
                epoch = System.currentTimeMillis();
                long start = SystemClock.elapsedRealtime();
                recorder.start();
                session.recording = true;
                long limit = start + session.seconds * 1000L;
                while (SystemClock.elapsedRealtime() < limit) {
                    if (!active() || !WindowProvider.canRecord(session.target)) throw new IOException();
                    Thread.sleep(250);
                }
                elapsed = SystemClock.elapsedRealtime() - start;
                recorder.stop();
                long drift = (System.currentTimeMillis() - epoch) - (SystemClock.elapsedRealtime() - start);
                if (Math.abs(drift) > 100 || !WindowProvider.canRecord(session.target)) throw new IOException();
            } finally {
                display.release();
            }
        } finally {
            recorder.release();
        }
        try (MediaMetadataRetriever metadata = new MediaMetadataRetriever()) {
            metadata.setDataSource(file.getFD());
            long duration = Long.parseLong(metadata.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION));
            return "OK " + epoch + " " + duration + " " + elapsed + " " + file.length();
        }
    }
}
