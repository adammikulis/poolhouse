package app.poolhouse.phone.bridge

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log

/**
 * Starts the node with nobody opening the app: after the phone restarts (Android sends this after the first unlock, when the app's
 * files and keys can be read) and after the app is updated. Only a phone that is in a pool and whose node is on. Android sends a
 * force-stopped app neither until it is opened.
 */
class NodeStarter : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        // `phone_check.py` reads these lines.
        when {
            !NodeSwitch.isOn(context) -> Log.i(TAG, "the node is off: not started")
            !NodeLibrary.inPool(NodeSwitch.root(context).path) -> Log.i(TAG, "in no pool: the node is not started")
            else -> NodeService.start(context)
        }
    }
}
