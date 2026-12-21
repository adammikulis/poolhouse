package app.poolhouse.phone.ui

import android.Manifest
import android.os.Build
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.Icon
import androidx.compose.material3.Snackbar
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.poolhouse.core.link.LinkOffer
import app.poolhouse.core.store.Connection
import app.poolhouse.core.store.PoolState
import app.poolhouse.core.theme.Section
import app.poolhouse.phone.Linking
import app.poolhouse.phone.PhoneViewModel
import app.poolhouse.phone.Screen
import app.poolhouse.phone.Tab
import app.poolhouse.phone.ui.components.Banner
import app.poolhouse.phone.ui.components.EmptyState
import app.poolhouse.phone.ui.theme.Icons
import app.poolhouse.theme.Pool
import app.poolhouse.theme.PoolhouseTheme
import app.poolhouse.theme.tint
import kotlinx.coroutines.delay

@Composable
fun AppRoot(model: PhoneViewModel) {
    val dark = model.theme.dark
    val pool = model.pool
    val home = model.linking is Linking.Off || model.linking is Linking.Ask
    val onTabs = home && model.screens.isEmpty()
    val activity = LocalActivity.current as? ComponentActivity
    DisposableEffect(dark, onTabs) {
        val clear = Color.Transparent.toArgb()
        // The bottom bar is navy in both themes, so the navigation icons above it are light.
        activity?.enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.auto(clear, clear) { dark },
            navigationBarStyle = if (onTabs || dark) SystemBarStyle.dark(clear) else SystemBarStyle.light(clear, clear),
        )
        onDispose {}
    }
    PoolhouseTheme(dark) {
        Surface(Modifier.fillMaxSize(), color = Pool.colors.bg, contentColor = Pool.colors.text) {
            val waiting = model.linking as? Linking.Permission
            val network = localNetwork(waiting, linked = pool?.link?.addresses?.let(model::blocked) == true) { granted ->
                if (waiting != null) {
                    if (granted) model.link(waiting.offer, waiting.name)
                    else model.cancelLinking("Android blocks the home network. Allow it to link, or allow it later in the app's permissions.")
                }
            }
            Column(Modifier.fillMaxSize().background(Pool.colors.surface).statusBarsPadding().background(Pool.colors.bg)) {
                if (network != null && pool != null) {
                    Banner("Android blocks the home network until you allow it.", Pool.colors.accentDim, Pool.colors.text, "Allow", network)
                }
                Box(Modifier.weight(1f).fillMaxWidth()) {
                    when (val linking = model.linking) {
                        is Linking.Choosing -> LinkScreen(model, linking.error)
                        is Linking.Scanning -> ScanScreen(onCode = model::scanned, onClose = { model.cancelLinking() })
                        is Linking.Permission -> {
                            BackHandler { model.cancelLinking() }
                            EmptyState("Allow the home network", "The phone reaches your computer over your home network or Tailscale, and Android asks first.",
                                action = "Allow", onAction = { network?.invoke() })
                        }
                        is Linking.Working -> LinkingScreen(linking.computer) { model.cancelLinking() }
                        is Linking.Confirm -> ConfirmScreen(linking.link, onMatch = model::confirmed, onDiffer = {
                            model.cancelLinking("The words differ, so this phone kept nothing. If the computer's Phones screen lists this phone, remove it there.")
                        }, onBack = { model.cancelLinking() })
                        // The app itself, with or without a computer.
                        is Linking.Off, is Linking.Ask -> Home(model)
                    }
                }
            }
            (model.linking as? Linking.Ask)?.let { ask -> AskDialog(ask.offer, pool?.link?.computer, model) }
        }
    }
}

/** Asked before an offered code is used: who it names and where, and, when a computer is linked, that its link is replaced. */
@Composable
private fun AskDialog(offer: LinkOffer, linked: String?, model: PhoneViewModel) {
    val computer = "${offer.computer.ifEmpty { "a computer" }} at ${offer.addresses.first()}"
    AlertDialog(
        onDismissRequest = { model.cancelLinking() },
        title = { Text(if (linked == null) "Link this phone?" else "Link another computer?") },
        text = {
            Text(
                if (linked == null) "This link connects the phone to $computer. Link only if your own computer is showing it."
                else "The phone is linked to $linked. Linking $computer replaces that link.",
            )
        },
        confirmButton = { TextButton({ model.link(offer, model.defaultName()) }) { Text(if (linked == null) "Link" else "Replace") } },
        dismissButton = { TextButton({ model.cancelLinking() }) { Text(if (linked == null) "Not now" else "Keep") } },
    )
}

/**
 * Asks for the local network once it is needed (Android 17 and later): for a code waiting to link, and for a linked computer the
 * phone may not reach. Null when nothing is missing, else the way to ask again; [answered] hears each answer.
 */
@Composable
private fun localNetwork(waiting: Linking.Permission?, linked: Boolean, answered: (Boolean) -> Unit): (() -> Unit)? {
    if (Build.VERSION.SDK_INT < 37) return null
    var granted by remember { mutableStateOf(false) }
    val heard by rememberUpdatedState(answered)
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        granted = it
        heard(it)
    }
    val needed = waiting != null || (linked && !granted)
    LaunchedEffect(waiting, linked) {
        if (needed) ask.launch(Manifest.permission.ACCESS_LOCAL_NETWORK)
    }
    return if (needed) ({ ask.launch(Manifest.permission.ACCESS_LOCAL_NETWORK) }) else null
}

fun Tab.section(): Section = when (this) {
    Tab.CHATS -> Section.CONVERSATIONS
    Tab.POOL -> Section.POOL
    Tab.WORK -> Section.WORK
    Tab.INBOX -> Section.MODELS
}

/** The tabs and their screens. Without a computer they are the phone's own; a computer adds the rest. */
@Composable
private fun Home(model: PhoneViewModel) {
    val pool = model.pool
    val state: PoolState? = pool?.store?.state?.collectAsStateWithLifecycle()?.value
    val connection = state?.connection
    if (connection is Connection.Unlinked) {
        LaunchedEffect(connection) { model.removedByComputer(connection.why) }
    }
    var directing by remember { mutableStateOf(false) }
    BackHandler(model.screens.isNotEmpty() || model.tab != Tab.CHATS) {
        if (model.screens.isNotEmpty()) model.back() else model.show(Tab.CHATS)
    }
    val top = model.screens.lastOrNull()
    Column(Modifier.fillMaxSize().then(if (top == null) Modifier else Modifier.navigationBarsPadding().imePadding())) {
        if (state?.canned == true) Banner("CANNED SAMPLE DATA: this is a test server, not your pool.", Color(Section.WORK.color), Color(0xFF1B1F3A))
        if (connection is Connection.Offline) {
            Banner("${connection.why} Showing what was last read.", Pool.colors.accentDim, Pool.colors.text, "Settings") { model.open(Screen.Settings) }
        } else if (connection is Connection.Connecting) {
            Banner("Connecting to ${state.computer}…", Pool.colors.sunken, Pool.colors.muted)
        }
        if (model.notice.isNotEmpty()) Banner(model.notice, Pool.colors.accentDim, Pool.colors.text, "OK", model::clearNotice)
        Box(Modifier.weight(1f).fillMaxWidth()) {
            when (top) {
                null -> when (model.tab) {
                    Tab.CHATS -> SessionsScreen(model, state)
                    Tab.POOL -> PoolScreen(model, pool, state)
                    Tab.WORK -> if (state != null) WorkScreen(model, state)
                        else NeedsComputer(model, "Work", "Delegates, jobs and schedules run on a computer; link one to follow and cancel them here.")
                    Tab.INBOX -> if (state != null) InboxScreen(model, state)
                        else NeedsComputer(model, "Inbox", "Questions and notices come from a computer's agents; link one to answer them here.")
                }
                is Screen.Conversation -> if (pool != null && state != null) ConversationScreen(model, pool, state, top.session)
                is Screen.Device -> if (pool != null && state != null) DeviceScreen(model, pool, state, top.id)
                is Screen.Work -> if (pool != null && state != null) WorkDetailScreen(model, pool, state, top.kind, top.id)
                is Screen.Settings -> SettingsScreen(model, pool, state)
            }
            if (top == null && model.tab != Tab.INBOX && pool != null) {
                ExtendedFloatingActionButton(
                    onClick = { directing = true },
                    containerColor = model.tab.section().tint(),
                    contentColor = Color(0xFF1B1F3A),
                    // The button's words are not read out on their own: the icon names it for a screen reader.
                    icon = { Icon(Icons.Plus, contentDescription = "Direct") },
                    text = { Text("Direct") },
                    modifier = Modifier.align(Alignment.BottomEnd).padding(16.dp),
                )
            }
            if (pool != null && state != null && state.notice.isNotEmpty()) {
                LaunchedEffect(state.notice) {
                    delay(4_000)
                    pool.store.clearNotice()
                }
                Snackbar(
                    modifier = Modifier.align(Alignment.BottomCenter).padding(start = 12.dp, end = 12.dp, bottom = if (top == null) 84.dp else 96.dp),
                    action = { TextButton(pool.store::clearNotice) { Text("OK", color = Pool.colors.accent) } },
                ) { Text(state.notice) }
            }
        }
        if (top == null) BottomBar(model.tab, state?.inbox?.value?.questions?.size ?: 0, model::show)
    }
    if (directing && pool != null && state != null) DirectSheet(model, pool, state, onClose = { directing = false })
}
