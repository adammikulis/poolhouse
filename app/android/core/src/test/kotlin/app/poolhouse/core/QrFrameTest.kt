package app.poolhouse.core

import app.poolhouse.core.api.PhoneJson
import app.poolhouse.core.link.readQr
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Test
import java.io.File

/** What the phone reads in a camera frame, against the symbols the page's encoder is checked against (tests/fixtures/qr-vectors.json). */
class QrFrameTest {
    private val symbols = PhoneJson.parseToJsonElement(
        File(System.getProperty("poolhouse.root"), "tests/fixtures/qr-vectors.json").readText(),
    ).jsonObject.getValue("symbols").jsonArray.map { it.jsonObject }

    /** A landscape grey frame with the symbol, `module` pixels a module, away from the middle as a hand holds it. */
    private fun frame(rows: List<String>, module: Int = 6, width: Int = 640, height: Int = 480): ByteArray {
        val side = (rows.size + 8) * module
        val pixels = ByteArray(width * height) { 190.toByte() }
        val left = width - side - 20
        val top = (height - side) / 3
        for (y in 0 until side) {
            for (x in 0 until side) {
                val dark = rows.getOrNull(y / module - 4)?.getOrNull(x / module - 4) == '1'
                pixels[(top + y) * width + left + x] = (if (dark) 30 else 235).toByte()
            }
        }
        return pixels
    }

    @Test
    fun readsEverySymbolThePageDraws() {
        assertEquals(4, symbols.size)
        for (symbol in symbols) {
            val rows = symbol.getValue("rows").jsonArray.map { it.jsonPrimitive.content }
            val height = maxOf(480, (rows.size + 8) * 6 + 40)
            val width = maxOf(640, height + 100)
            assertEquals(symbol.getValue("text").jsonPrimitive.content, readQr(frame(rows, width = width, height = height), width, height))
        }
    }

    @Test
    fun aFrameWithoutACodeReadsAsNothing() {
        assertNull(readQr(ByteArray(640 * 480) { (it % 251).toByte() }, 640, 480))
    }

    @Test
    fun aFrameOfTheWrongSizeIsRefused() {
        assertThrows(IllegalArgumentException::class.java) { readQr(ByteArray(10), 4, 4) }
    }
}
