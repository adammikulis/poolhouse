package app.poolhouse.tailspike;

import android.app.Activity;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.net.Uri;
import android.os.Bundle;
import android.util.Log;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.util.Collections;
import org.json.JSONArray;
import org.json.JSONObject;

/** Loads the library, hands it this phone's interfaces and takes a fresh node as far as its sign-in link. Signs in to nothing. */
public final class Spike extends Activity {
    private static final String TAG = "PHTAIL";

    static {
        System.loadLibrary("poolhousetail");
        System.loadLibrary("tailshim");
    }

    private static native void setInterfaces(String json);
    private static native String interfaces();
    private static native long start(String dir, String device);
    private static native String signIn(long node, int milliseconds);
    private static native void close(long node);

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        new Thread(this::probe).start();
    }

    private void probe() {
        try {
            try {
                interfaces();
                Log.i(TAG, "without the app's list: Go listed the interfaces itself");
            } catch (RuntimeException refused) {
                Log.i(TAG, "without the app's list: " + refused.getMessage());
            }
            setInterfaces(listed().toString());
            Log.i(TAG, "interfaces supplied");
            long node = start(getFilesDir() + "/tail", "spike");
            Log.i(TAG, "started");
            try {
                JSONArray seen = new JSONObject(interfaces()).getJSONArray("interfaces");
                StringBuilder names = new StringBuilder();
                for (int i = 0; i < seen.length(); i++) {
                    JSONObject one = seen.getJSONObject(i);
                    names.append(' ').append(one.getString("name")).append(one.getBoolean("up") ? "(up)" : "(down)");
                }
                Log.i(TAG, "interfaces: " + seen.length() + " listed:" + names);
                JSONObject status = new JSONObject(signIn(node, 60_000));
                // The link adds a node to the account of whoever opens it, so only its host is logged.
                Log.i(TAG, "state: " + status.getString("state") + "; sign-in link: at "
                        + Uri.parse(status.getString("sign_in_url")).getHost());
            } finally {
                close(node);
            }
            Log.i(TAG, "closed");
        } catch (Exception failed) {
            Log.e(TAG, "failed: " + failed.getMessage());
        }
        Log.i(TAG, "done");
    }

    private JSONObject listed() throws Exception {
        JSONArray list = new JSONArray();
        for (NetworkInterface one : Collections.list(NetworkInterface.getNetworkInterfaces())) {
            JSONArray addresses = new JSONArray();
            for (InterfaceAddress at : one.getInterfaceAddresses()) {
                // Java writes an IPv6 link-local address with its zone, which a prefix cannot carry.
                String host = at.getAddress().getHostAddress().split("%")[0];
                addresses.put(host + "/" + at.getNetworkPrefixLength());
            }
            list.put(new JSONObject().put("name", one.getName()).put("index", one.getIndex()).put("mtu", one.getMTU())
                    .put("up", one.isUp()).put("loopback", one.isLoopback()).put("point_to_point", one.isPointToPoint())
                    .put("multicast", one.supportsMulticast()).put("addresses", addresses));
        }
        ConnectivityManager connectivity = getSystemService(ConnectivityManager.class);
        LinkProperties active = connectivity.getLinkProperties(connectivity.getActiveNetwork());
        String route = active == null ? "" : active.getInterfaceName();
        return new JSONObject().put("default", route).put("interfaces", list);
    }
}
