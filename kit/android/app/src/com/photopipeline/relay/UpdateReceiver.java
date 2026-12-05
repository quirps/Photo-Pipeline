package com.photopipeline.relay;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import android.widget.Toast;

public class UpdateReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        String message = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT);
            if (confirm != null) {
                confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                try {
                    context.startActivity(confirm);
                } catch (Exception error) {
                    Toast.makeText(context, "Cannot open installer: " + error.getMessage(),
                            Toast.LENGTH_LONG).show();
                }
            }
        } else if (status == PackageInstaller.STATUS_SUCCESS) {
            UploadService.prefs(context).edit()
                    .putString("status", "App updated. Reopen Pipeline Relay.")
                    .apply();
        } else {
            String text = "Update failed: " + (message == null ? "status " + status : message);
            UploadService.prefs(context).edit().putString("status", text).apply();
            Toast.makeText(context, text, Toast.LENGTH_LONG).show();
        }
    }
}
