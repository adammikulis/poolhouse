package app.poolhouse.phone.bridge

import android.content.Context
import app.poolhouse.core.link.Address
import app.poolhouse.core.net.Link
import org.json.JSONArray
import org.json.JSONObject

/** The link the phone keeps (no secret: the key stays in the Keystore). The app is excluded from backups. */
class LinkStore(context: Context) {
    private val store = context.getSharedPreferences("poolhouse", Context.MODE_PRIVATE)

    var link: Link?
        get() = runCatching {
            val o = JSONObject(store.getString("link", null) ?: return null)
            val addresses = o.getJSONArray("addresses")
            Link(
                phone = o.getString("phone"),
                pin = o.getString("pin"),
                computer = o.getString("computer"),
                words = o.getString("words"),
                addresses = (0 until addresses.length()).mapNotNull { Address.parse(addresses.getString(it)) },
                clockOffsetMs = o.optLong("clockOffsetMs"),
            )
        }.getOrNull()
        set(value) {
            val edit = store.edit()
            if (value == null) {
                edit.remove("link")
            } else {
                val o = JSONObject().put("phone", value.phone).put("pin", value.pin).put("computer", value.computer).put("words", value.words)
                    .put("addresses", JSONArray(value.addresses.map { it.authority })).put("clockOffsetMs", value.clockOffsetMs)
                edit.putString("link", o.toString())
            }
            edit.apply()
        }
}
