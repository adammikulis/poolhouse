package app.poolhouse.phone.bridge

import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.NetworkInterface
import java.util.Collections

/**
 * The list of this phone's network interfaces for the node's Tailscale library, which Android does not let list them itself
 * (tailscale issue 17311). It is written where the node reads it (`tailnet/interfaces.json` in the node's state), at the start and
 * each time the default network changes. No VPN permission is asked for.
 */
internal object TailInterfaces {
    fun keep(context: Context, state: File) {
        val connectivity = context.getSystemService(ConnectivityManager::class.java)
        write(connectivity, state, connectivity.getLinkProperties(connectivity.activeNetwork))
        connectivity.registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
            override fun onLinkPropertiesChanged(network: Network, properties: LinkProperties) = write(connectivity, state, properties)
        })
    }

    private fun write(connectivity: ConnectivityManager, state: File, active: LinkProperties?) {
        try {
            val list = JSONArray()
            for (one in Collections.list(NetworkInterface.getNetworkInterfaces())) {
                val addresses = JSONArray()
                // Java writes an IPv6 link-local address with its zone, which a prefix cannot carry.
                for (at in one.interfaceAddresses) addresses.put("${at.address.hostAddress!!.substringBefore('%')}/${at.networkPrefixLength}")
                list.put(JSONObject().put("name", one.name).put("index", one.index).put("mtu", one.mtu).put("up", one.isUp)
                    .put("loopback", one.isLoopback).put("point_to_point", one.isPointToPoint).put("multicast", one.supportsMulticast())
                    .put("addresses", addresses))
            }
            val folder = File(state, "tailnet").apply { mkdirs() }
            val fresh = File(folder, "interfaces.new")
            fresh.writeText(JSONObject().put("default", active?.interfaceName ?: "").put("interfaces", list).toString())
            fresh.renameTo(File(folder, "interfaces.json"))
        } catch (failed: Exception) {
            Log.w(TAG, "the network interfaces could not be listed for Tailscale", failed)
        }
    }
}
