package app.poolhouse.core.link

import com.google.zxing.BinaryBitmap
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.ReaderException
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader

/**
 * The text of the QR code in one grayscale camera frame (a byte a pixel, row by row), or null when the frame shows none.
 * The phone reads codes itself: the WebView's detector is a Google Play services module that is often absent, and then
 * reads nothing and says nothing.
 */
fun readQr(luminance: ByteArray, width: Int, height: Int): String? {
    require(width > 0 && height > 0 && luminance.size == width * height) { "A frame is one byte for each of its width × height pixels." }
    val frame = PlanarYUVLuminanceSource(luminance, width, height, 0, 0, width, height, false)
    return try {
        QRCodeReader().decode(BinaryBitmap(HybridBinarizer(frame))).text
    } catch (_: ReaderException) {
        null
    }
}
