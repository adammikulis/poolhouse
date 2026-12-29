package app.poolhouse.phone.bridge

import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Looper
import android.util.Base64
import android.webkit.WebView
import app.poolhouse.core.link.LinkOffer
import app.poolhouse.core.link.linkPhone
import app.poolhouse.core.link.readQr
import app.poolhouse.core.net.Link
import app.poolhouse.core.net.PhoneApi
import app.poolhouse.core.net.PhoneClient
import app.poolhouse.core.net.PhoneError
import app.poolhouse.llm.android.DownloadService
import app.poolhouse.llm.android.LocalModels
import app.poolhouse.llm.android.PoolNode
import app.poolhouse.llm.android.phoneRoom
import app.poolhouse.llm.engine.Caller
import app.poolhouse.llm.engine.CancelToken
import app.poolhouse.llm.engine.ChatTurn
import app.poolhouse.llm.engine.Finish
import app.poolhouse.llm.engine.GenerationOptions
import app.poolhouse.llm.engine.Role
import app.poolhouse.llm.model.Catalog
import app.poolhouse.llm.model.gigabytes
import app.poolhouse.llm.model.verdict
import app.tauri.annotation.Command
import app.tauri.annotation.InvokeArg
import app.tauri.annotation.TauriPlugin
import app.tauri.plugin.Channel
import app.tauri.plugin.Invoke
import app.tauri.plugin.JSArray
import app.tauri.plugin.JSObject
import app.tauri.plugin.Plugin
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.net.ssl.HttpsURLConnection
import kotlin.concurrent.thread

@InvokeArg
class LinkArgs {
    var offer: String? = null
    var address: String? = null
    var code: String? = null
}

@InvokeArg
class NodeArgs {
    var on: Boolean = true
}

@InvokeArg
class ConfirmArgs {
    var keep: Boolean = false
}

@InvokeArg
class RequestArgs {
    lateinit var id: String
    lateinit var method: String
    lateinit var path: String
    var headers: Map<String, String> = emptyMap()
    var body: String = ""
    lateinit var channel: Channel
}

@InvokeArg
class FetchArgs {
    lateinit var method: String
    lateinit var path: String
}

@InvokeArg
class FrameArgs {
    lateinit var data: String
    var width: Int = 0
    var height: Int = 0
}

@InvokeArg
class IdArgs {
    var id: String = ""
}

@InvokeArg
class TurnArg {
    var role: String = "user"
    var text: String = ""
}

@InvokeArg
class ChatArgs {
    lateinit var id: String
    var turns: List<TurnArg> = emptyList()
    lateinit var channel: Channel
}

/** The request headers a page may send on: the rest (cookies, the webview's own) are the phone's business, not the computer's. */
private val PASSED = setOf("accept", "content-type", "x-poolhouse-ui", "last-event-id", "cache-control")

/** The answer headers the webview is given. */
private val RETURNED = setOf("content-type", "cache-control", "content-security-policy", "etag", "last-modified", "content-disposition")

private const val CHUNK = 64 * 1024

/** Android 17's permission to reach a computer on the home network (and Tailscale's addresses). */
private const val LOCAL_NETWORK = "android.permission.ACCESS_LOCAL_NETWORK"

/** The phone's own page and the linked computer's pages: Tauri counts both as local, so the plugin tells them apart itself. */
private const val OWN_PAGE = "tauri.localhost"
private const val COMPUTER_PAGE = "computer.localhost"

/** What every request of a page says: it comes from the Poolhouse page (the computer's listener gives it the phone's own page session). */
private val PAGE = mapOf("X-Poolhouse-UI" to "1")

/**
 * The phone's native half of the app (`app/poolhouse-phone` is the Rust half): the link to a computer, made with a key in the
 * Keystore and the computer's pinned certificate; the signed requests of the computer's own pages; and the model on the phone.
 * Nothing here is reachable from a page except through the commands its capability grants (`app/src-tauri/capabilities`).
 */
@TauriPlugin
class PhonePlugin(private val activity: Activity) : Plugin(activity) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val links = LinkStore(activity)
    private val running = ConcurrentHashMap<String, HttpsURLConnection>()
    private var webView: WebView? = null

    @Volatile private var client: PhoneClient? = links.link?.let { link -> KeystoreKey.existing()?.let { PhoneClient(link, it) } }

    /** A link the computer proved and the person has not yet checked; kept only when its words match. */
    @Volatile private var pending: Link? = null

    /** A `poolhouse://link` address the phone was opened with, filled into the page. */
    @Volatile private var offer: LinkOffer? = null

    @Volatile private var chatting: CancelToken? = null

    override fun load(webView: WebView) {
        this.webView = webView
        activity.intent?.let { take(it, show = false) }
        client?.let { PoolNode.worker(activity, PhoneApi(it)) }
    }

    override fun onNewIntent(intent: Intent) {
        take(intent, show = true)
    }

    private fun take(intent: Intent, show: Boolean) {
        val data = intent.dataString ?: return
        if (!data.startsWith("poolhouse://link")) return
        offer = LinkOffer.parse(data).getOrNull() ?: return
        // Any app or page can open such an address: it only fills the phone's page, which names the computer before anything is done.
        if (show) webView?.post { webView?.loadUrl("http://tauri.localhost/?stay") }
    }

    private fun failure(error: Throwable): String = when (error) {
        is PhoneError -> error.message ?: "The computer refused."
        is IllegalArgumentException -> error.message ?: "That is not a Poolhouse link."
        else -> error.message ?: error.javaClass.simpleName
    }

    /** The host of the page the webview shows now (the only frame that can call the plugin). */
    private fun pageHost(): String? {
        val view = webView ?: return null
        if (Looper.myLooper() == Looper.getMainLooper()) return view.url?.let { Uri.parse(it).host }
        var host: String? = null
        val read = CountDownLatch(1)
        view.post { host = view.url?.let { Uri.parse(it).host }; read.countDown() }
        read.await(2, TimeUnit.SECONDS)
        return host
    }

    /**
     * Whether the calling page may use a command meant for `host`'s page: linking, unlinking and the model on the phone are the
     * phone's own page's; the signed requests are the computer's pages'. A page of the computer (which shows what models write)
     * can never unlink the phone or link it elsewhere.
     */
    private fun allowed(invoke: Invoke, host: String): Boolean {
        if (pageHost() == host) return true
        invoke.reject("This page may not ask that of the phone.")
        return false
    }

    /** Whether Android lets the app reach the local network; when not, it asks the person. */
    private fun askNetwork(): Boolean {
        if (Build.VERSION.SDK_INT < 37 || activity.checkSelfPermission(LOCAL_NETWORK) == PackageManager.PERMISSION_GRANTED) return true
        activity.runOnUiThread { activity.requestPermissions(arrayOf(LOCAL_NETWORK), 7450) }
        return false
    }

    /** [askNetwork] for a command that needs the network now: without it, the call says to try again. */
    private fun network(invoke: Invoke): Boolean {
        if (askNetwork()) return true
        invoke.reject("Android asks whether Poolhouse may reach devices on your network. Allow it, then try again.")
        return false
    }

    /** Whether the node's own use of the network has been asked about since the app opened. */
    @Volatile private var askedForNode = false

    private fun background(invoke: Invoke, work: suspend () -> JSObject?): Job = scope.launch {
        try {
            invoke.resolve(work())
        } catch (error: Throwable) {
            invoke.reject(failure(error))
        }
    }

    @Command
    fun state(invoke: Invoke) {
        val link = client?.link
        val result = JSObject().put("linked", link != null)
        if (link != null) result.put("computer", link.computer).put("words", link.words)
        pending?.let { result.put("pending", JSObject().put("computer", it.computer).put("words", it.words)) }
        offer?.let { result.put("offer", JSObject().put("address", it.addresses.firstOrNull()?.authority ?: "").put("code", it.code)) }
        invoke.resolve(result)
    }

    @Command
    fun nodeState(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        val on = NodeService.up(activity)
        // The node's own sockets join a pool and reach its members, and cannot ask Android: the app asks once the node is in use.
        if (on && !askedForNode) {
            askedForNode = true
            askNetwork()
        }
        invoke.resolve(JSObject().put("on", on))
    }

    /** Turn this phone's node on or off. Off stops its service now and keeps it from starting again. */
    @Command
    fun setNode(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        val on = invoke.parseArgs(NodeArgs::class.java).on
        NodeSwitch.set(activity, on)
        if (on) NodeService.start(activity) else activity.stopService(Intent(activity, NodeService::class.java))
        invoke.resolve(JSObject().put("on", on))
    }

    @Command
    fun link(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        if (!network(invoke)) return
        val args = invoke.parseArgs(LinkArgs::class.java)
        background(invoke) {
            val asked = when {
                !args.offer.isNullOrBlank() -> LinkOffer.parse(args.offer!!).getOrThrow()
                offer != null && offer!!.addresses.firstOrNull()?.authority == args.address?.trim() -> offer!!
                else -> LinkOffer.typed(args.address ?: "", args.code ?: "").getOrThrow()
            }
            val key = KeystoreKey.create()
            val made = linkPhone(asked, listOf(Build.MANUFACTURER, Build.MODEL).joinToString(" "), key)
            pending = made
            offer = null
            JSObject().put("computer", made.computer).put("words", made.words)
        }
    }

    @Command
    fun confirm(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        val keep = invoke.parseArgs(ConfirmArgs::class.java).keep
        val made = pending
        pending = null
        if (made == null) {
            invoke.reject("No link is waiting to be checked.")
            return
        }
        if (!keep) {
            KeystoreKey.delete()
            invoke.resolve()
            return
        }
        val key = KeystoreKey.existing()
        if (key == null) {
            invoke.reject("The phone's key is gone. Link again.")
            return
        }
        links.link = made
        client = PhoneClient(made, key).also { PoolNode.worker(activity, PhoneApi(it)) }
        invoke.resolve()
    }

    /** The text of the QR code in one camera frame (grey, a byte a pixel), for every scanner on the phone's page. */
    @Command
    fun readCode(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        val args = invoke.parseArgs(FrameArgs::class.java)
        background(invoke) {
            val text = readQr(Base64.decode(args.data, Base64.DEFAULT), args.width, args.height)
            JSObject().apply { text?.let { put("text", it) } }
        }
    }

    @Command
    fun unlink(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        val linked = client
        background(invoke) {
            // The computer forgets the phone first when it can; the phone forgets the computer either way.
            linked?.let { runCatching { PhoneApi(it).unlink() } }
            PoolNode.current()?.setEnabled(false)
            client = null
            links.link = null
            KeystoreKey.delete()
            null
        }
    }

    private fun linked(): PhoneClient = client ?: throw PhoneError.Unlinked("No computer is linked. Link one on the phone's page.")

    private fun headersOf(connection: HttpsURLConnection): JSObject {
        val out = JSObject()
        for ((name, values) in connection.headerFields) {
            if (name != null && name.lowercase() in RETURNED && values.isNotEmpty()) out.put(name.lowercase(), values.joinToString(", "))
        }
        return out
    }

    /** A page or file of the computer's pages, whole: what the `computer` scheme serves. */
    @Command
    fun fetch(invoke: Invoke) {
        val args = invoke.parseArgs(FetchArgs::class.java)
        background(invoke) {
            val connection = linked().page(args.method, args.path, mapOf("Accept" to "*/*") + PAGE, null)
            try {
                val status = connection.responseCode
                val stream = if (status >= 400) connection.errorStream else connection.inputStream
                val body = stream?.use { it.readBytes() } ?: ByteArray(0)
                JSObject().put("status", status).put("headers", headersOf(connection)).put("body", Base64.encodeToString(body, Base64.NO_WRAP))
            } finally {
                connection.disconnect()
            }
        }
    }

    /** A page's own `fetch()`: answered with the status and headers, then the body as it arrives, over the channel. */
    @Command
    fun request(invoke: Invoke) {
        if (!allowed(invoke, COMPUTER_PAGE)) return
        if (!network(invoke)) return
        val args = invoke.parseArgs(RequestArgs::class.java)
        scope.launch {
            val connection = try {
                val body = if (args.body.isEmpty() && args.method in setOf("GET", "HEAD")) null else Base64.decode(args.body, Base64.DEFAULT)
                val headers = args.headers.filterKeys { it.lowercase() in PASSED && it.lowercase() != "x-poolhouse-ui" } + PAGE
                linked().page(args.method, args.path, headers, body)
            } catch (error: Throwable) {
                invoke.reject(failure(error))
                return@launch
            }
            running[args.id] = connection
            try {
                val status = connection.responseCode
                invoke.resolve(JSObject().put("status", status).put("headers", headersOf(connection)))
                val stream = if (status >= 400) connection.errorStream else connection.inputStream
                stream?.use { input ->
                    val buffer = ByteArray(CHUNK)
                    while (true) {
                        val read = input.read(buffer, 0, buffer.size)
                        if (read < 0) break
                        args.channel.send(JSObject().put("data", Base64.encodeToString(buffer, 0, read, Base64.NO_WRAP)))
                    }
                }
                args.channel.send(JSObject().put("end", true))
            } catch (error: IOException) {
                args.channel.send(JSObject().put("error", if (running.containsKey(args.id)) "The connection to the computer broke." else "Cancelled."))
            } finally {
                running.remove(args.id)
                connection.disconnect()
            }
        }
    }

    @Command
    fun cancel(invoke: Invoke) {
        if (!allowed(invoke, COMPUTER_PAGE)) return
        val id = invoke.parseArgs(IdArgs::class.java).id
        running.remove(id)?.let { open -> thread { runCatching { open.disconnect() } } }
        invoke.resolve()
    }

    @Command
    fun models(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        background(invoke) {
            val models = LocalModels.of(activity)
            val room = phoneRoom(activity, models.store.freeSpace())
            val download = DownloadService.state.value
            val chosen = models.chosen()
            val list = JSArray()
            for (model in Catalog.models) {
                val stored = models.store.stored(model)
                val fit = verdict(model, room, stored, models.measuredMemory(model))
                val entry = JSObject().put("id", model.id).put("title", model.title).put("about", model.about).put("bytes", model.bytes)
                    .put("stored", stored).put("installed", models.store.installed(model)).put("chosen", chosen?.id == model.id)
                    .put("verdict", fit.words).put("downloadable", fit.downloadable).put("licence", model.licence.name)
                download?.takeIf { it.model == model.id }?.let {
                    entry.put("download", JSObject().put("held", it.held).put("running", it.running).put("failure", it.failure))
                }
                list.put(entry)
            }
            JSObject().put("models", list).put(
                "room",
                "${gigabytes(room.availableMemory)} of ${gigabytes(room.totalMemory)} memory free, ${gigabytes(room.freeStorage)} storage free. " +
                    "Nothing downloads until you ask.",
            )
        }
    }

    @Command
    fun download(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        val id = invoke.parseArgs(IdArgs::class.java).id
        if (Catalog.byId(id) == null) return invoke.reject("No such model.")
        DownloadService.start(activity, id)
        invoke.resolve()
    }

    @Command
    fun stopDownload(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        DownloadService.stop()
        invoke.resolve()
    }

    @Command
    fun useModel(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        val model = Catalog.byId(invoke.parseArgs(IdArgs::class.java).id) ?: return invoke.reject("No such model.")
        LocalModels.of(activity).choose(model)
        invoke.resolve()
    }

    @Command
    fun deleteModel(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        val model = Catalog.byId(invoke.parseArgs(IdArgs::class.java).id) ?: return invoke.reject("No such model.")
        background(invoke) {
            LocalModels.of(activity).delete(model)
            null
        }
    }

    /** A reply of the model on the phone to `turns`, its text sent over the channel as it is written. */
    @Command
    fun chat(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        val args = invoke.parseArgs(ChatArgs::class.java)
        val model = Catalog.byId(args.id) ?: return invoke.reject("No such model.")
        if (chatting != null) return invoke.reject("The model is still answering.")
        val cancel = CancelToken()
        chatting = cancel
        val turns = args.turns.map { ChatTurn(if (it.role == "assistant") Role.ASSISTANT else Role.USER, it.text) }
        thread(name = "local-chat") {
            try {
                val result = LocalModels.of(activity).generate(
                    Caller.PERSON, model, turns, GenerationOptions(), cancel,
                    onLoaded = { loaded -> args.channel.send(JSObject().put("loaded", loaded.accelerator.label)) },
                ) { piece -> args.channel.send(JSObject().put("text", piece)) }
                val stats = result.stats
                val note = when (result.finish) {
                    Finish.CANCELLED -> "Stopped."
                    else -> listOfNotNull(
                        stats.timeToFirstTokenMs?.let { "first word %.1f s".format(it / 1000.0) },
                        stats.outputTokensPerSecond?.let { "%.0f tokens/s".format(it) },
                        stats.outputTokens?.let { "$it tokens" },
                    ).joinToString(" · ") + if (result.finish == Finish.LENGTH) " · cut at its length limit" else ""
                }
                invoke.resolve(JSObject().put("note", note))
            } catch (error: Throwable) {
                invoke.reject(error.message ?: "The model could not answer.")
            } finally {
                chatting = null
            }
        }
    }

    @Command
    fun stopChat(invoke: Invoke) {
        if (!allowed(invoke, OWN_PAGE)) return
        chatting?.cancel("Stopped.")
        invoke.resolve()
    }
}
