package app.poolhouse.phone.bridge

import android.app.ActivityManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.drawable.Icon
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import org.json.JSONArray
import java.io.File
import kotlin.concurrent.thread

private const val CHANNEL = "poolhouse-node"
private const val NOTICE = 43
private const val APPROVALS = "poolhouse-approvals"
private const val APPROVAL_NOTICE = 44
/** What the daemon writes of the requests that wait for this phone (`poolhouse.phone_approvals`). */
private const val WAITING = "approvals-waiting.json"
private const val WATCH_MS = 3_000L
internal const val TAG = "PoolhouseNode"
private const val LOG_BYTES = 1L shl 20
private const val LONGEST_PAUSE = 60_000L
private const val STOP = "app.poolhouse.phone.STOP_NODE"

/** The node, in the app's Rust library (`app/src-tauri/src/phone_node.rs`). */
internal object NodeLibrary {
    init {
        System.loadLibrary("poolhouse_app_lib")
    }

    /** Tell this process where the phone's state root is, and whether the node is up there, for the app's page to ask its daemon. */
    external fun place(root: String, up: Boolean)

    /** Whether the phone is an active member of a pool, by the record its node keeps under `root`. */
    external fun inPool(root: String): Boolean

    /** Start the node of the state root `root` with `seed` as its key; empty when it started, else why not. */
    external fun start(root: String, seed: ByteArray): String
}

/**
 * The phone as a node of its own, kept running: the node (a thread of this process) and the daemon that answers the phone's page (the
 * Python the app carries, a child of this process), with the multicast lock that lets the node hear pools nearby. A foreground service,
 * so Android keeps the process while the app is not on the screen, and starts it again when it ends it. It has a process of its own
 * (`:node`), apart from the app's screens and its model: stopping it ends that process, and with it the node.
 *
 * The keys are unwrapped from Android Keystore here (`NodeKeys`): the node's is handed to it in this process, the daemon's on its
 * standard input. Neither is in an argument, an environment variable or a file in the clear.
 */
class NodeService : Service() {
    private var multicast: WifiManager.MulticastLock? = null
    private var keeper: Thread? = null
    private var watcher: Thread? = null

    @Volatile private var daemon: Process? = null

    @Volatile private var ending = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        getSystemService(NotificationManager::class.java)
            .createNotificationChannel(NotificationChannel(CHANNEL, "This phone in your pools", NotificationManager.IMPORTANCE_LOW))
        startForeground(NOTICE, notice("Starting."), ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
        if (intent?.action == STOP) NodeSwitch.set(this, on = false)
        if (!NodeSwitch.isOn(this)) {
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }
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
        if (watcher == null) {
            watcher = thread(name = "poolhouse-approvals", isDaemon = true) { watch() }
        }
        return START_STICKY
    }

    /** Post a notification for each request that newly waits for this phone, and take away those that no longer do. */
    private fun watch() {
        val notices = getSystemService(NotificationManager::class.java)
        notices.createNotificationChannel(NotificationChannel(APPROVALS, "Requests waiting for you", NotificationManager.IMPORTANCE_HIGH))
        val waiting = File(NodeSwitch.root(this), WAITING)
        waiting.delete()
        val shown = mutableSetOf<String>()
        while (!ending) {
            try {
                val list = if (waiting.exists()) JSONArray(waiting.readText()) else JSONArray()
                val now = (0 until list.length()).map { list.getJSONObject(it) }.associateBy { it.getString("id") }
                for ((id, each) in now) {
                    if (shown.add(id)) notices.notify(id, APPROVAL_NOTICE, asked(each.getString("computer"), each.getString("title")))
                }
                for (id in shown - now.keys) notices.cancel(id, APPROVAL_NOTICE)
                shown.retainAll(now.keys)
                Thread.sleep(WATCH_MS)
            } catch (ended: InterruptedException) {
                return
            } catch (unreadable: Exception) {
                Log.w(TAG, "the requests that wait could not be read", unreadable)
                Thread.sleep(WATCH_MS)
            }
        }
    }

    private fun asked(computer: String, title: String): Notification =
        Notification.Builder(this, APPROVALS)
            .setSmallIcon(android.R.drawable.ic_lock_lock)
            .setContentTitle("$computer is waiting for you")
            .setContentText(title)
            .setStyle(Notification.BigTextStyle().bigText(title))
            .setContentIntent(opening())
            .setAutoCancel(true)
            .build()

    private fun opening(): PendingIntent? =
        packageManager.getLaunchIntentForPackage(packageName)?.let { PendingIntent.getActivity(this, 0, it, PendingIntent.FLAG_IMMUTABLE) }

    override fun onDestroy() {
        ending = true
        watcher?.interrupt()
        keeper?.interrupt()
        daemon?.destroy()
        multicast?.release()
        super.onDestroy()
        // The node's threads have no end of their own, and the process is theirs alone.
        android.os.Process.killProcess(android.os.Process.myPid())
    }

    private fun keep() {
        val files = filesDir.canonicalFile
        val root = NodeSwitch.root(this)
        val home = root.parentFile!!.apply { mkdirs() }
        name(File(root, "node"))
        TailInterfaces.keep(this, File(root, "node"))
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
            // `-P`: nothing is imported from the folder it starts in, which is the app's files.
            "$libraries/libpoolhouse_python.so", "-u", "-P", "-m", "poolhouse.cli.daemon", "--android-app", "--name", deviceName(),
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
        val stop = PendingIntent.getService(this, 1, Intent(this, NodeService::class.java).setAction(STOP), PendingIntent.FLAG_IMMUTABLE)
        return Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
            .setContentTitle("Poolhouse")
            .setContentText(text)
            .setContentIntent(opening())
            .addAction(Notification.Action.Builder(null as Icon?, "Stop", stop).build())
            .setOngoing(true)
            .build()
    }

    companion object {
        /** Whether this process asked for the node's service. */
        @Volatile private var asked = false

        /** Whether the node is up or coming up: it is on, and the phone is in a pool or its service was asked for. */
        fun up(context: Context): Boolean =
            NodeSwitch.isOn(context) && (asked || NodeLibrary.inPool(NodeSwitch.root(context).path) || running(context))

        /**
         * As the app opens, by its icon or by a link anything may hand it: a phone in a pool is its node from then. One in no pool
         * starts none, so it listens on nothing, until the person turns the node on to found or join a pool.
         */
        fun open(context: Context) {
            val root = NodeSwitch.root(context).path
            if (NodeLibrary.inPool(root)) start(context) else NodeLibrary.place(root, up(context))
        }

        /**
         * Start the node's service, unless the person turned the node off. Android lets an app do this while the person is in it, and
         * after the phone's restart or the app's update (`NodeStarter`).
         */
        fun start(context: Context) {
            val on = NodeSwitch.isOn(context)
            NodeLibrary.place(NodeSwitch.root(context).path, on)
            if (!on) return
            asked = true
            runCatching { context.startForegroundService(Intent(context, NodeService::class.java)) }
                .onFailure { Log.w(TAG, "the node's service could not start: ${it.javaClass.simpleName}") }
        }

        @Suppress("DEPRECATION") // since Android 8 it names the caller's own services only, which is all this asks about
        private fun running(context: Context): Boolean = context.getSystemService(ActivityManager::class.java)
            .getRunningServices(Int.MAX_VALUE).any { it.service.className == NodeService::class.java.name }
    }
}
