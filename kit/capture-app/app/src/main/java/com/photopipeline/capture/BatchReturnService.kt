package com.photopipeline.capture

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

/**
 * Foreground service wrapper for the batch return leg so Android does not kill
 * the wait/poll/download/POST when the app is backgrounded or the screen locks.
 */
class BatchReturnService : Service() {
    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val app = applicationContext
        ensureChannel(app)
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(NOTIF_ID, buildNotification(app), ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
            } else {
                startForeground(NOTIF_ID, buildNotification(app))
            }
        } catch (_: Exception) {
        }
        val job = BatchReturn.pendingJob(app)
        if (job == null) {
            stopSelfSafely()
            return START_NOT_STICKY
        }
        synchronized(lock) {
            if (active) return START_STICKY
            active = true
        }
        Thread({
            try {
                BatchReturn.run(
                    app,
                    job.optString("workBase"),
                    job.optString("workToken"),
                    job.optString("homeBase"),
                    job.optString("homeToken"),
                    job.optString("name")
                )
            } catch (_: Exception) {
            } finally {
                synchronized(lock) { active = false }
                stopSelfSafely()
            }
        }, "batch-return-service").start()
        return START_STICKY
    }

    private fun stopSelfSafely() {
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                stopForeground(STOP_FOREGROUND_REMOVE)
            } else {
                @Suppress("DEPRECATION")
                stopForeground(true)
            }
        } catch (_: Exception) {
        }
        stopSelf()
    }

    private fun ensureChannel(app: Context) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val manager = app.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            if (manager.getNotificationChannel(CHANNEL_ID) == null) {
                val channel = NotificationChannel(
                    CHANNEL_ID,
                    "Batch return",
                    NotificationManager.IMPORTANCE_LOW
                )
                channel.description = "Staged image return to the work server"
                manager.createNotificationChannel(channel)
            }
        }
    }

    private fun buildNotification(app: Context): Notification {
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(app, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(app)
        }
        return builder
            .setContentTitle("Photo Pipeline")
            .setContentText("Returning staged images to the work server")
            .setSmallIcon(android.R.drawable.stat_sys_upload)
            .setOngoing(true)
            .build()
    }

    companion object {
        private const val CHANNEL_ID = "batch-return"
        private const val NOTIF_ID = 4201
        private val lock = Any()
        @Volatile
        private var active = false

        fun begin(app: Context) {
            val intent = Intent(app, BatchReturnService::class.java)
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    app.startForegroundService(intent)
                } else {
                    app.startService(intent)
                }
            } catch (_: Exception) {
            }
        }
    }
}
