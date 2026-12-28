package app.poolhouse.phone

import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.view.View
import androidx.activity.enableEdgeToEdge
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import app.poolhouse.phone.bridge.NodeService

class MainActivity : TauriActivity() {
  override fun onCreate(savedInstanceState: Bundle?) {
    enableEdgeToEdge()
    super.onCreate(savedInstanceState)
    // Edge to edge draws the page under the status bar and the gesture bar; the page starts below the one and ends above the other.
    val content = findViewById<View>(android.R.id.content)
    ViewCompat.setOnApplyWindowInsetsListener(content) { view, insets ->
      val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
      view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
      insets
    }
    // The phone's node runs from the first time the app is opened, in its own foreground service.
    NodeService.start(this)
    ask()
  }

  /** What the node needs a person to allow: its notice (Android 13) and, on Android 17, speaking to devices on the local network. */
  private fun ask() {
    val needed = buildList {
      if (Build.VERSION.SDK_INT >= 33) add("android.permission.POST_NOTIFICATIONS")
      if (Build.VERSION.SDK_INT >= 37) add("android.permission.ACCESS_LOCAL_NETWORK")
    }.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
    if (needed.isNotEmpty()) requestPermissions(needed.toTypedArray(), 7451)
  }
}
