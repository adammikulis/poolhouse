package app.poolhouse.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class SignedTest {
    @Test
    fun `the bytes are the node's canonical JSON`() {
        val challenge = mapOf("node" to "n", "v" to 1, "text" to "a \"b\"\nc\\d", "action" to mapOf("kind" to "grants", "grants" to listOf(mapOf("review" to false, "lasts_ms" to 600000L))))
        assertEquals(
            "poolhouse/approval/v1\n{\"action\":{\"grants\":[{\"lasts_ms\":600000,\"review\":false}],\"kind\":\"grants\"},\"decision\":\"deny\",\"key\":\"ab\",\"node\":\"n\"," +
                "\"text\":\"a \\\"b\\\"\\nc\\\\d\",\"v\":1}",
            String(Signed.decision(challenge, "deny", "ab", "n")),
        )
        assertEquals(
            "poolhouse/approval-waits/v1\n{\"actions\":[\"file_delete\",\"link_write\"],\"at_ms\":5,\"key\":\"k\",\"node\":\"n\",\"op\":\"approval_waits\"}",
            String(Signed.waits("n", "k", listOf("link_write", "file_delete"), 5)),
        )
        assertThrows(IllegalArgumentException::class.java) { Signed.decision(challenge, "approve", "ab", "another computer") }
    }
}
