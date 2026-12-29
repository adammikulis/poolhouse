package app.poolhouse.phone.bridge

import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Looper
import android.util.Base64
import android.webkit.WebView
import app.poolhouse.core.Signed
import app.poolhouse.core.readQr
import app.poolhouse.llm.android.DownloadService
import app.poolhouse.llm.android.LocalModels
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
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

@InvokeArg
class NodeArgs {
    var on: Boolean = true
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
class ChoicesArgs {
    lateinit var node: String
    lateinit var computer: String
    var actions: List<String> = emptyList()
}

@InvokeArg
class DecisionArgs {
    lateinit var challenge: String
    lateinit var decision: String
    lateinit var computer: String
    lateinit var node: String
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

/** Android 17's permission to reach a computer on the home network (and Tailscale's addresses). */
private const val LOCAL_NETWORK = "android.permission.ACCESS_LOCAL_NETWORK"

/** The phone's own page: the only one the plugin answers. */
private const val OWN_PAGE = "tauri.localhost"

/**
 * The phone's native half of the app (`app/poolhouse-phone` is the Rust half): this phone's node, the camera frames a scanner reads
 * and the model on the phone. Nothing here is reachable from a page except through the commands its capability grants
 * (`app/src-tauri/capabilities`).
 */
@TauriPlugin
class PhonePlugin(private val activity: Activity) : Plugin(activity) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var webView: WebView? = null

    @Volatile private var chatting: CancelToken? = null

    override fun load(webView: WebView) {
        this.webView = webView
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

    /** Whether the calling page is the phone's own; no other page is answered. */
    private fun allowed(invoke: Invoke): Boolean {
        if (pageHost() == OWN_PAGE) return true
        invoke.reject("This page may not ask that of the phone.")
        return false
    }

    /** Whether Android lets the app reach the local network; when not, it asks the person. */
    private fun askNetwork(): Boolean {
        if (Build.VERSION.SDK_INT < 37 || activity.checkSelfPermission(LOCAL_NETWORK) == PackageManager.PERMISSION_GRANTED) return true
        activity.runOnUiThread { activity.requestPermissions(arrayOf(LOCAL_NETWORK), 1) }
        return false
    }

    /** Whether the node's own use of the network has been asked about since the app opened. */
    @Volatile private var askedForNode = false

    private fun background(invoke: Invoke, work: suspend () -> JSObject?): Job = scope.launch {
        try {
            invoke.resolve(work())
        } catch (error: Throwable) {
            invoke.reject(error.message ?: error.javaClass.simpleName)
        }
    }

    @Command
    fun nodeState(invoke: Invoke) {
        if (!allowed(invoke)) return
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
        if (!allowed(invoke)) return
        val on = invoke.parseArgs(NodeArgs::class.java).on
        NodeSwitch.set(activity, on)
        if (on) NodeService.start(activity) else activity.stopService(Intent(activity, NodeService::class.java))
        invoke.resolve(JSObject().put("on", on))
    }

    /** The text of the QR code in one camera frame (grey, a byte a pixel), for every scanner on the phone's page. */
    @Command
    fun readCode(invoke: Invoke) {
        if (!allowed(invoke)) return
        val args = invoke.parseArgs(FrameArgs::class.java)
        background(invoke) {
            val text = readQr(Base64.decode(args.data, Base64.DEFAULT), args.width, args.height)
            JSObject().apply { text?.let { put("text", it) } }
        }
    }

    /** The fingerprint of this phone's approval key, empty before the first choice made one. */
    @Command
    fun approvalKey(invoke: Invoke) {
        if (!allowed(invoke)) return
        invoke.resolve(JSObject().put("key", ApprovalKey.public()?.let { ApprovalKey.fingerprint(it) } ?: ""))
    }

    /** Sign which actions of a computer wait for this phone, once the person unlocks the prompt that lists them. */
    @Command
    fun signChoices(invoke: Invoke) {
        if (!allowed(invoke)) return
        val args = invoke.parseArgs(ChoicesArgs::class.java)
        signed(invoke) {
            val public = ApprovalKey.made(activity)
            val at = System.currentTimeMillis()
            val actions = args.actions.sorted()
            val listed = if (actions.isEmpty()) "nothing" else actions.joinToString(", ")
            val result = JSObject().put("public", public).put("at_ms", at).put("actions", JSArray().apply { actions.forEach { put(it) } })
            Triple("Ask me before ${args.computer} does: $listed", Signed.waits(args.node, ApprovalKey.fingerprint(public), actions, at), result)
        }
    }

    /** Sign the answer to a computer's request, once the person unlocks the prompt that shows the request's own text. */
    @Command
    fun signDecision(invoke: Invoke) {
        if (!allowed(invoke)) return
        val args = invoke.parseArgs(DecisionArgs::class.java)
        if (args.decision !in setOf("approve", "approve_repeat", "deny")) return invoke.reject("A decision is approve or deny.")
        signed(invoke) {
            val public = checkNotNull(ApprovalKey.public()) { "This phone has no approval key: choose what waits first." }
            val key = ApprovalKey.fingerprint(public)
            val challenge = plain(JSONObject(args.challenge)) as Map<*, *>
            @Suppress("UNCHECKED_CAST")
            val bytes = Signed.decision(challenge as Map<String, Any?>, args.decision, key, args.node)
            val word = if (args.decision == "deny") "Deny" else "Approve"
            Triple("$word on ${args.computer}:\n${challenge["text"]}", bytes, JSObject().put("signer", key))
        }
    }

    /** Run `prepare` (what the prompt says, the bytes to sign and the answer to add the signature to) and sign. */
    private fun signed(invoke: Invoke, prepare: () -> Triple<String, ByteArray, JSObject>) {
        try {
            val (text, bytes, result) = prepare()
            ApprovalKey.sign(activity, "Poolhouse", text, bytes) { sig, why ->
                if (sig == null) invoke.reject(why) else invoke.resolve(result.put("sig", sig))
            }
        } catch (error: Exception) {
            invoke.reject(error.message ?: error.javaClass.simpleName)
        }
    }

    /** A parsed JSON value as plain maps, lists and scalars, which `Signed` writes back in the node's form. */
    private fun plain(value: Any?): Any? = when (value) {
        is JSONObject -> value.keys().asSequence().associateWith { plain(value.get(it)) }
        is JSONArray -> List(value.length()) { plain(value.get(it)) }
        JSONObject.NULL -> null
        else -> value
    }

    @Command
    fun models(invoke: Invoke) {
        if (!allowed(invoke)) return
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
        if (!allowed(invoke)) return
        val id = invoke.parseArgs(IdArgs::class.java).id
        if (Catalog.byId(id) == null) return invoke.reject("No such model.")
        DownloadService.start(activity, id)
        invoke.resolve()
    }

    @Command
    fun stopDownload(invoke: Invoke) {
        if (!allowed(invoke)) return
        DownloadService.stop()
        invoke.resolve()
    }

    @Command
    fun useModel(invoke: Invoke) {
        if (!allowed(invoke)) return
        val model = Catalog.byId(invoke.parseArgs(IdArgs::class.java).id) ?: return invoke.reject("No such model.")
        LocalModels.of(activity).choose(model)
        invoke.resolve()
    }

    @Command
    fun deleteModel(invoke: Invoke) {
        if (!allowed(invoke)) return
        val model = Catalog.byId(invoke.parseArgs(IdArgs::class.java).id) ?: return invoke.reject("No such model.")
        background(invoke) {
            LocalModels.of(activity).delete(model)
            null
        }
    }

    /** A reply of the model on the phone to `turns`, its text sent over the channel as it is written. */
    @Command
    fun chat(invoke: Invoke) {
        if (!allowed(invoke)) return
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
        if (!allowed(invoke)) return
        chatting?.cancel("Stopped.")
        invoke.resolve()
    }
}
