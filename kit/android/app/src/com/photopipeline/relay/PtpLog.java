package com.photopipeline.relay;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.RandomAccessFile;
import java.text.SimpleDateFormat;
import java.util.ArrayDeque;
import java.util.Date;
import java.util.Locale;

/**
 * Debug log shared by the PTP client and the Android service.
 *
 * Deliberately uses only java.* so the same CanonPtp.java compiles and runs in
 * the JVM camera simulator (tools/canon_ptp_sim), which has no android.* stubs
 * beyond android.hardware.usb.
 */
public final class PtpLog {
    private static final long MAX_BYTES = 2L * 1024 * 1024;
    private static final Object LOCK = new Object();
    private static final SimpleDateFormat TIME = new SimpleDateFormat("HH:mm:ss.SSS", Locale.US);
    private static final SimpleDateFormat STAMP = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss.SSS", Locale.US);

    private static File file;

    private PtpLog() {
    }

    public static void init(File target) {
        if (target == null) return;
        synchronized (LOCK) {
            if (file != null && file.getAbsolutePath().equals(target.getAbsolutePath())) return;
            file = target;
            append("----- log opened " + STAMP.format(new Date()) + " -----\n");
        }
    }

    public static String path() {
        synchronized (LOCK) {
            return file == null ? "(no file)" : file.getAbsolutePath();
        }
    }

    public static long size() {
        synchronized (LOCK) {
            return file == null ? 0 : file.length();
        }
    }

    public static void clear() {
        synchronized (LOCK) {
            if (file != null) {
                //noinspection ResultOfMethodCallIgnored
                file.delete();
                append("----- log cleared " + STAMP.format(new Date()) + " -----\n");
            }
        }
    }

    public static void d(String message) {
        log("D", message);
    }

    public static void w(String message) {
        log("W", message);
    }

    public static void e(String message, Throwable error) {
        String suffix = "";
        if (error != null) {
            suffix = " | " + error;
            StackTraceElement[] trace = error.getStackTrace();
            if (trace != null && trace.length > 0) suffix += " @ " + trace[0];
        }
        log("E", message + suffix);
    }

    public static void log(String level, String message) {
        String line = "PTP " + TIME.format(new Date()) + " " + level + " " + message;
        try {
            System.out.println(line);
        } catch (Throwable ignored) {
        }
        synchronized (LOCK) {
            append(line + "\n");
        }
    }

    public static String dump(int maxLines) {
        synchronized (LOCK) {
            if (file == null || !file.exists()) return "(no ptp log file)";
            ArrayDeque<String> tail = new ArrayDeque<>();
            try (BufferedReader reader = new BufferedReader(new InputStreamReader(new FileInputStream(file), "UTF-8"))) {
                String line;
                while ((line = reader.readLine()) != null) {
                    if (tail.size() >= maxLines) tail.removeFirst();
                    tail.addLast(line);
                }
            } catch (Exception error) {
                return "(cannot read " + path() + ": " + error + ")";
            }
            StringBuilder sb = new StringBuilder();
            for (String line : tail) sb.append(line).append('\n');
            return sb.toString();
        }
    }

    private static void append(String text) {
        if (file == null) return;
        try {
            File parent = file.getParentFile();
            if (parent != null && !parent.exists()) {
                //noinspection ResultOfMethodCallIgnored
                parent.mkdirs();
            }
            if (file.length() > MAX_BYTES) trim();
            try (FileOutputStream out = new FileOutputStream(file, true)) {
                out.write(text.getBytes("UTF-8"));
            }
        } catch (Throwable ignored) {
        }
    }

    private static void trim() {
        try {
            long size = file.length();
            long keep = MAX_BYTES / 2;
            if (size <= keep) return;
            try (RandomAccessFile raf = new RandomAccessFile(file, "rw")) {
                raf.seek(size - keep);
                int b;
                while ((b = raf.read()) != -1 && b != '\n') {
                    // skip the partial first line
                }
                long start = raf.getFilePointer();
                byte[] buffer = new byte[(int) (size - start)];
                raf.seek(start);
                raf.readFully(buffer);
                raf.setLength(0);
                raf.seek(0);
                raf.write(buffer);
            }
        } catch (IOException ignored) {
        }
    }
}
