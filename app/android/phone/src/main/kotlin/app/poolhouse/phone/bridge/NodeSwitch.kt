package app.poolhouse.phone.bridge

import android.content.Context
import java.io.File

/** The file in the state folder that says the person turned this phone's node off (`phone_node::OFF` reads the same one). */
private const val OFF = "node-off"

/** Whether the person lets this phone be a node. It is on until they turn it off, and off stays off across restarts and updates. */
object NodeSwitch {
    /**
     * The phone's state root. Android names an app's folders through a symlink (/data/user/0); Poolhouse refuses a symlink on the way
     * to a key, so it is given the real ones.
     */
    fun root(context: Context): File = File(context.filesDir.canonicalFile, "home/.poolhouse")

    fun isOn(context: Context): Boolean = !File(root(context), OFF).exists()

    fun set(context: Context, on: Boolean) {
        val off = File(root(context), OFF)
        if (on) {
            off.delete()
        } else {
            off.parentFile?.mkdirs()
            off.createNewFile()
        }
    }
}
