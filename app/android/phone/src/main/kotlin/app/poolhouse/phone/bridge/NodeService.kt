package app.poolhouse.phone.bridge

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import java.io.File
import kotlin.concurrent.thread

private const val CHANNEL = "poolhouse-node"
private const val NOTICE = 43
private const val TAG = "PoolhouseNode"
private const val LOG_BYTES = 1L shl 20
private const val LONGEST_PAUSE = 60_000L

/** The node, in the app's Rust library (`app/src-tauri/src/phone_node.rs`). */
private object NodeLibrary {
    init {
        System.loadLibrary("poolhouse_app_lib")
    }

    /** Start the node of the state root `root` with `seed` as its key; empty when it started, else why not. */
    external fun start(root: String, seed: ByteArray): String
}

/**
 * The phone as a node of its own, kept running: the node (a thread of this process) and the daemon that answers the phone's page (the
 * Python the app carries, a child of this process), with the multicast lock that lets the node hear pools nearby. A foreground service,
 * so Android keeps the process while the app is not on the screen, and starts it again when it ends it.
 *
 * The keys are unwrapped from Android Keystore here (`NodeKeys`): the node's is handed to it in this process, the daemon's on its
 * standard input. Neither is in an argument, an environment variable or a file in the clear.
 */
class NodeService : Service() {
    private var multicast: WifiManager.MulticastLock? = null
    private var keeper: Thread? = null

    @Volatile private var daemon: Process? = null

    @Volatile private var ending = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        getSystemService(NotificationManager::class.java)
            .createNotificationChannel(NotificationChannel(CHANNEL, "This phone in your pools", NotificationManager.IMPORTANCE_LOW))
        startForeground(NOTICE, notice("Starting."), ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
        if (keeper == null) {
            multicast = applicationContext.getSystemService(WifiManager::class.java).createMulticastLock(CHANNEL).apply {
                setReferenceCounted(false)
                acquire()
            }
            keeper = thread(name = "poolhouse-daemon") {
                try {
                    keep()
                } catch (ended: InterruptedException) {
                    Log.i(TAG, "the node's service ended")
                } catch (error: Exception) {
                    Log.e(TAG, "the node could not run", error)
                    show("The node could not run: ${error.message}")
                }
            }
        }
        return START_STICKY
    }

    override fun onDestroy() {
        ending = true
        keeper?.interrupt()
        daemon?.destroy()
        multicast?.release()
        super.onDestroy()
    }

    private fun keep() {
        // Android names an app's folders through a symlink (/data/user/0); Poolhouse refuses a symlink on the way to a key, so it is given the real ones.
        val files = filesDir.canonicalFile
        val home = File(files, "home").apply { mkdirs() }
        val root = File(home, ".poolhouse")
        name(File(root, "node"))
        val refused = NodeLibrary.start(root.path, NodeKeys.secret(this, "node"))
        check(refused.isEmpty()) { refused }
        val python = NodeBundle.python(files, assets)
        val authorities = NodeBundle.authorities(files)
        var pause = 1_000L
        while (!ending) {
            val started = SystemClock.elapsedRealtime()
            val run = run(python, home, authorities)
            daemon = run
            show("This phone is a node of your pools.")
            val code = run.waitFor()
            if (ending) break
            Log.w(TAG, "the daemon ended with $code; its log is in the app's files (daemon.log)")
            // One that ran for a while is started again at once; one that fails at once waits longer each time.
            pause = if (SystemClock.elapsedRealtime() - started > LONGEST_PAUSE) 1_000L else minOf(pause * 2, LONGEST_PAUSE)
            show("Starting again.")
            Thread.sleep(pause)
        }
    }

    private fun run(python: File, home: File, authorities: File): Process {
        val libraries = applicationInfo.nativeLibraryDir
        val log = File(home.parentFile, "daemon.log")
        if (log.length() > LOG_BYTES) log.delete()
        val command = ProcessBuilder(
            "$libraries/libpoolhouse_python.so", "-u", "-m", "poolhouse.cli.daemon", "--android-app", "--name", deviceName(),
        ).directory(home).redirectErrorStream(true).redirectOutput(ProcessBuilder.Redirect.appendTo(log))
        command.environment().putAll(
            mapOf(
                "PYTHONHOME" to python.path,
                "LD_LIBRARY_PATH" to libraries,
                "HOME" to home.path,
                "TMPDIR" to cacheDir.canonicalPath,
                "SSL_CERT_FILE" to authorities.path,
                // The OpenSSL CPython carries has no legacy provider, which nothing here uses.
                "CRYPTOGRAPHY_OPENSSL_NO_LEGACY" to "1",
            ),
        )
        val started = command.start()
        val master = NodeKeys.secret(this, "daemon").joinToString("") { "%02x".format(it) }
        started.outputStream.use { it.write("$master\n".toByteArray()) }
        return started
    }

    /** The name pool members see, unless the person gave the node another: Android has no host name to take. */
    private fun name(state: File) {
        val kept = File(state, "device-name")
        if (kept.exists()) return
        state.mkdirs()
        kept.writeText(deviceName())
    }

    private fun deviceName(): String = Settings.Global.getString(contentResolver, Settings.Global.DEVICE_NAME) ?: Build.MODEL

    private fun show(text: String) {
        getSystemService(NotificationManager::class.java).notify(NOTICE, notice(text))
    }

    private fun notice(text: String): Notification {
        val open = packageManager.getLaunchIntentForPackage(packageName)
            ?.let { PendingIntent.getActivity(this, 0, it, PendingIntent.FLAG_IMMUTABLE) }
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
            .setContentTitle("Poolhouse")
            .setContentText(text)
            .setContentIntent(open)
            .setOngoing(true)
            .build()
    }

    companion object {
        /** Start the node's service; Android lets an app do this while the person is in it. */
        fun start(context: Context) {
            runCatching { context.startForegroundService(Intent(context, NodeService::class.java)) }
                .onFailure { Log.w(TAG, "the node's service could not start: ${it.javaClass.simpleName}") }
        }
    }
}
