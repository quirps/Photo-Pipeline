package com.photopipeline.relay;

import android.Manifest;
import android.app.Activity;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.graphics.Color;
import android.graphics.Typeface;
import android.hardware.usb.UsbManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;
import android.provider.Settings;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class MainActivity extends Activity {
    private static final int REQ_PICK = 21;
    private static final int REQ_PERMS = 11;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private TextView status;
    private TextView active;
    private TextView details;
    private EditText server;
    private EditText barcode;
    private Button watch;
    private Button cameraToggle;
    private boolean polling;

    private final BroadcastReceiver usbReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            if (!CanonCamera.ACTION_USB_PERMISSION.equals(intent.getAction())) return;
            boolean granted = intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false);
            if (granted) {
                CanonCamera.importNow(MainActivity.this);
                toast("USB access granted. Importing from the camera.");
            } else {
                toast("USB access denied. Tap Import Canon and allow it.");
            }
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        File logDir = getExternalFilesDir(null);
        if (logDir == null) logDir = getFilesDir();
        PtpLog.init(new File(logDir, "ptp-debug.log"));
        PtpLog.d("activity: onCreate, log=" + PtpLog.path());
        setContentView(buildUi());
        IntentFilter filter = new IntentFilter(CanonCamera.ACTION_USB_PERMISSION);
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(usbReceiver, filter, Context.RECEIVER_NOT_EXPORTED);
        } else {
            registerReceiver(usbReceiver, filter);
        }
        requestNeededPermissions();
        handleIntent(getIntent());
        if (!UploadService.prefs(this).contains("auto")) {
            UploadService.prefs(this).edit().putBoolean("auto", true).apply();
        }
        if (!UploadService.prefs(this).contains("cam_watch")) {
            UploadService.prefs(this).edit().putBoolean("cam_watch", true).apply();
        }
        if (UploadService.prefs(this).getBoolean("auto", true)) {
            UploadService.start(this);
        }
        String action = getIntent() == null ? null : getIntent().getAction();
        if (UsbManager.ACTION_USB_DEVICE_ATTACHED.equals(action)
                || (CanonCamera.findCanon(this) != null && UploadService.prefs(this).getBoolean("cam_watch", true))) {
            handler.postDelayed(new Runnable() {
                @Override
                public void run() {
                    CanonCamera.requestPermission(MainActivity.this);
                }
            }, 1200);
        }
        refreshUi();
    }

    @Override
    protected void onDestroy() {
        try {
            unregisterReceiver(usbReceiver);
        } catch (Exception ignored) {
        }
        super.onDestroy();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        handleIntent(intent);
    }

    @Override
    protected void onResume() {
        super.onResume();
        polling = true;
        refreshUi();
    }

    @Override
    protected void onPause() {
        polling = false;
        handler.removeCallbacksAndMessages(null);
        super.onPause();
    }

    private View buildUi() {
        int pad = dp(18);
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(Color.rgb(11, 13, 16));
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(pad, pad, pad, pad);
        scroll.addView(root);

        TextView title = new TextView(this);
        title.setText("Pipeline Relay");
        title.setTextColor(Color.rgb(238, 242, 247));
        title.setTextSize(24);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        root.addView(title);

        TextView sub = new TextView(this);
        sub.setText("New camera photos upload to the PC pipeline automatically.");
        sub.setTextColor(Color.rgb(154, 166, 178));
        sub.setTextSize(13);
        sub.setPadding(0, dp(4), 0, dp(14));
        root.addView(sub);

        status = new TextView(this);
        status.setTextColor(Color.rgb(201, 247, 225));
        status.setTextSize(15);
        status.setPadding(0, 0, 0, dp(6));
        root.addView(status);

        active = new TextView(this);
        active.setTextColor(Color.rgb(185, 204, 247));
        active.setTextSize(15);
        active.setTypeface(Typeface.MONOSPACE);
        active.setPadding(0, 0, 0, dp(10));
        root.addView(active);

        details = new TextView(this);
        details.setTextColor(Color.rgb(154, 166, 178));
        details.setTextSize(12);
        details.setPadding(0, 0, 0, dp(14));
        root.addView(details);

        root.addView(label("PC server"));
        server = new EditText(this);
        server.setSingleLine(true);
        server.setInputType(InputType.TYPE_TEXT_VARIATION_URI);
        server.setTextColor(Color.rgb(238, 242, 247));
        server.setText(UploadService.prefs(this).getString("server", UploadService.DEFAULT_SERVER));
        root.addView(server, matchWrap());

        root.addView(label("Barcode override, optional"));
        barcode = new EditText(this);
        barcode.setSingleLine(true);
        barcode.setTextColor(Color.rgb(238, 242, 247));
        barcode.setHint("Leave empty to use the PC's active item");
        barcode.setHintTextColor(Color.rgb(120, 130, 142));
        barcode.setText(UploadService.prefs(this).getString("barcode", ""));
        root.addView(barcode, matchWrap());

        Button save = button("Save settings");
        save.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                String url = server.getText().toString().trim().replaceAll("/+$", "");
                if (url.isEmpty()) url = UploadService.DEFAULT_SERVER;
                UploadService.prefs(MainActivity.this).edit()
                        .putString("server", url)
                        .putString("barcode", barcode.getText().toString().trim())
                        .apply();
                server.setText(url);
                toast("Saved");
                refreshUi();
            }
        });
        root.addView(save, matchWrap());

        Button update = button("Check for app update");
        update.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                Updater.checkAndUpdate(MainActivity.this);
            }
        });
        root.addView(update, matchWrap());

        watch = button("Stop auto-upload");
        watch.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                boolean auto = UploadService.prefs(MainActivity.this).getBoolean("auto", true);
                UploadService.prefs(MainActivity.this).edit().putBoolean("auto", !auto).apply();
                if (auto) {
                    UploadService.stop(MainActivity.this);
                } else {
                    UploadService.start(MainActivity.this);
                }
                refreshUi();
            }
        });
        root.addView(watch, matchWrap());

        Button recent = button("Upload the last 20 photos now");
        recent.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                uploadRecent();
            }
        });
        root.addView(recent, matchWrap());

        Button pick = button("Choose photos from the phone");
        pick.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType("image/*");
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                startActivityForResult(intent, REQ_PICK);
            }
        });
        root.addView(pick, matchWrap());

        Button camera = button("Open the phone camera");
        camera.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                try {
                    startActivity(new Intent(MediaStore.INTENT_ACTION_STILL_IMAGE_CAMERA));
                } catch (Exception error) {
                    toast("No camera app: " + error.getMessage());
                }
            }
        });
        root.addView(camera, matchWrap());

        Button canon = button("Import Canon over USB (built in)");
        canon.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                CanonCamera.requestPermission(MainActivity.this);
            }
        });
        root.addView(canon, matchWrap());

        Button diag = button("USB diagnostics (list all devices)");
        diag.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                UsbDiagnostics.runAndShow(MainActivity.this, false);
            }
        });
        root.addView(diag, matchWrap());

        Button diagSend = button("Send USB diagnostics to PC");
        diagSend.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                UsbDiagnostics.runAndShow(MainActivity.this, true);
            }
        });
        root.addView(diagSend, matchWrap());

        cameraToggle = button("Camera auto-import: on");
        cameraToggle.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                boolean enabled = UploadService.prefs(MainActivity.this).getBoolean("cam_watch", true);
                UploadService.prefs(MainActivity.this).edit().putBoolean("cam_watch", !enabled).apply();
                if (!enabled) CanonCamera.importNow(MainActivity.this);
                refreshUi();
            }
        });
        root.addView(cameraToggle, matchWrap());

        Button download = button("Open camera download app (fallback)");
        download.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                String[] packages = {
                        "com.qdev.qdslrdashboard",
                        "jp.co.canon.ic.cameraconnect",
                        "com.chainfire.dslrcontroller"
                };
                for (String name : packages) {
                    Intent launch = getPackageManager().getLaunchIntentForPackage(name);
                    if (launch != null) {
                        startActivity(launch);
                        toast("Download shots there; this app uploads them automatically.");
                        return;
                    }
                }
                toast("Install qDslrDashboard for USB or Canon Camera Connect for Wi-Fi, then reopen.");
            }
        });
        root.addView(download, matchWrap());

        Button reset = button("Reset upload history");
        reset.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                UploadService.prefs(MainActivity.this).edit()
                        .remove("uploaded")
                        .putLong("last_scan_id", 0)
                        .putString("status", "History reset")
                        .apply();
                toast("History reset");
                refreshUi();
            }
        });
        root.addView(reset, matchWrap());

        Button battery = button("Allow background: battery settings");
        battery.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                try {
                    startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
                    toast("Set Pipeline Relay to Unrestricted.");
                } catch (Exception error) {
                    toast("Open Settings, Battery, and set Pipeline Relay to Unrestricted.");
                }
            }
        });
        root.addView(battery, matchWrap());

        TextView help = new TextView(this);
        help.setText("Built-in USB import talks Canon PTP directly. Camera set to PTP, USB-C to Mini-B, tap Import Canon and allow USB access. New shots download to the phone and upload automatically. Wi-Fi Canon Camera Connect, the phone camera, the picker, and Share to Pipeline Relay are fallback methods.");
        help.setTextColor(Color.rgb(154, 166, 178));
        help.setTextSize(12);
        help.setPadding(0, dp(16), 0, dp(8));
        root.addView(help);

        return scroll;
    }

    private TextView label(String text) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextColor(Color.rgb(154, 166, 178));
        view.setTextSize(12);
        view.setPadding(0, dp(10), 0, dp(4));
        return view;
    }

    private Button button(String text) {
        Button button = new Button(this);
        button.setText(text);
        button.setAllCaps(false);
        return button;
    }

    private LinearLayout.LayoutParams matchWrap() {
        return new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
    }

    private int dp(int value) {
        return (int) (value * getResources().getDisplayMetrics().density);
    }

    private void toast(String text) {
        Toast.makeText(this, text, Toast.LENGTH_LONG).show();
    }

    private void requestNeededPermissions() {
        ArrayList<String> wanted = new ArrayList<>();
        if (Build.VERSION.SDK_INT >= 33) {
            if (checkSelfPermission(Manifest.permission.READ_MEDIA_IMAGES) != PackageManager.PERMISSION_GRANTED) {
                wanted.add(Manifest.permission.READ_MEDIA_IMAGES);
            }
            if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                wanted.add(Manifest.permission.POST_NOTIFICATIONS);
            }
        } else if (checkSelfPermission(Manifest.permission.READ_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
            wanted.add(Manifest.permission.READ_EXTERNAL_STORAGE);
        }
        if (!wanted.isEmpty()) {
            requestPermissions(wanted.toArray(new String[0]), REQ_PERMS);
        }
    }

    private void handleIntent(Intent intent) {
        if (intent == null) return;
        String action = intent.getAction();
        if (Intent.ACTION_SEND.equals(action)) {
            Uri uri = intent.getParcelableExtra(Intent.EXTRA_STREAM);
            if (uri != null) {
                ArrayList<Uri> one = new ArrayList<>();
                one.add(uri);
                UploadService.enqueue(this, one);
                toast("Sending to the pipeline");
            }
        } else if (Intent.ACTION_SEND_MULTIPLE.equals(action)) {
            ArrayList<Uri> uris = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (uris != null && !uris.isEmpty()) {
                UploadService.enqueue(this, uris);
                toast("Sending " + uris.size() + " photos");
            }
        }
    }

    private void uploadRecent() {
        executor.execute(new Runnable() {
            @Override
            public void run() {
                ArrayList<Uri> uris = new ArrayList<>();
                try (Cursor cursor = getContentResolver().query(
                        MediaStore.Images.Media.EXTERNAL_CONTENT_URI,
                        new String[]{MediaStore.Images.Media._ID},
                        null, null,
                        MediaStore.Images.Media.DATE_ADDED + " DESC")) {
                    if (cursor != null) {
                        int column = cursor.getColumnIndexOrThrow(MediaStore.Images.Media._ID);
                        while (cursor.moveToNext() && uris.size() < 20) {
                            uris.add(Uri.withAppendedPath(
                                    MediaStore.Images.Media.EXTERNAL_CONTENT_URI,
                                    String.valueOf(cursor.getLong(column))));
                        }
                    }
                } catch (Exception ignored) {
                }
                final int count = uris.size();
                if (count > 0) UploadService.enqueue(MainActivity.this, uris);
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        toast(count == 0 ? "No photos found" : "Sending " + count + " photos");
                        refreshUi();
                    }
                });
            }
        });
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQ_PICK || resultCode != RESULT_OK || data == null) return;
        ArrayList<Uri> uris = new ArrayList<>();
        if (data.getClipData() != null) {
            for (int index = 0; index < data.getClipData().getItemCount(); index++) {
                uris.add(data.getClipData().getItemAt(index).getUri());
            }
        } else if (data.getData() != null) {
            uris.add(data.getData());
        }
        if (!uris.isEmpty()) UploadService.enqueue(this, uris);
        toast("Sending " + uris.size() + " photos");
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(requestCode, permissions, results);
        if (requestCode == REQ_PERMS) refreshUi();
    }

    private void refreshUi() {
        SharedPreferences prefs = UploadService.prefs(this);
        boolean auto = prefs.getBoolean("auto", true);
        watch.setText(auto ? "Stop auto-upload" : "Start auto-upload");
        if (cameraToggle != null) {
            boolean cam = prefs.getBoolean("cam_watch", true);
            cameraToggle.setText(cam ? "Camera auto-import: on" : "Camera auto-import: off");
        }
        String cam = prefs.getString("cam_status", "");
        String upload = prefs.getString("status", "Starting...");
        status.setText(cam.isEmpty() ? upload : cam);
        long lastOk = prefs.getLong("last_ok", 0);
        details.setText("Upload: " + upload
                + "\nServer " + prefs.getString("server", UploadService.DEFAULT_SERVER)
                + (lastOk > 0 ? "\nLast upload " + android.text.format.DateFormat.format("MMM d, HH:mm:ss", lastOk) : ""));
        if (!polling) return;
        handler.removeCallbacksAndMessages(null);
        handler.postDelayed(new Runnable() {
            @Override
            public void run() {
                if (!polling) return;
                checkServer();
                refreshUi();
            }
        }, 4000);
    }

    private void checkServer() {
        final String base = UploadService.prefs(this).getString("server", UploadService.DEFAULT_SERVER);
        executor.execute(new Runnable() {
            @Override
            public void run() {
                String activeBarcode = "";
                String health = "";
                try {
                    JSONObject info = new JSONObject(get(base + "/api/info"));
                    activeBarcode = info.optString("active_barcode", "");
                    health = "online";
                } catch (Exception error) {
                    health = "offline: " + error.getMessage();
                }
                final String activeText = activeBarcode;
                final String healthText = health;
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        active.setText("PC active item: " + (activeText.isEmpty() ? "none (scan on PC)" : activeText));
                        details.setText("Upload: " + UploadService.prefs(MainActivity.this).getString("status", "")
                                + "\nServer " + base + "  |  " + healthText);
                    }
                });
            }
        });
    }

    private String get(String url) throws Exception {
        HttpURLConnection connection = (HttpURLConnection) new URL(url).openConnection();
        connection.setConnectTimeout(5000);
        connection.setReadTimeout(5000);
        try {
            int code = connection.getResponseCode();
            InputStream stream = code >= 400 ? connection.getErrorStream() : connection.getInputStream();
            if (stream == null) return "";
            StringBuilder builder = new StringBuilder();
            try (BufferedReader reader = new BufferedReader(new InputStreamReader(stream))) {
                String line;
                while ((line = reader.readLine()) != null) builder.append(line);
            }
            return builder.toString();
        } finally {
            connection.disconnect();
        }
    }
}
