package app.poolhouse.core

/**
 * The bytes the phone's approval key signs, as the node rebuilds them (`poolhouse_node::row::canonical`): JSON with sorted keys and no
 * spaces, after a line that names what is signed.
 */
object Signed {
    /**
     * An answer (`approve`, `approve_repeat` or `deny`) to the request whose `challenge` the computer whose node is `node` wrote. A
     * challenge of another computer is not signed, so one computer cannot have the phone answer for another.
     */
    fun decision(challenge: Map<String, Any?>, decision: String, key: String, node: String): ByteArray {
        require(challenge["node"] == node) { "That request is not one of the computer that sent it, so nothing was signed." }
        return "poolhouse/approval/v1\n${canonical(challenge + mapOf("decision" to decision, "key" to key))}".toByteArray()
    }

    /** The actions of the computer whose node is `node` that wait for this phone. */
    fun waits(node: String, key: String, actions: List<String>, atMs: Long): ByteArray {
        val body = mapOf("op" to "approval_waits", "node" to node, "key" to key, "actions" to actions.sorted(), "at_ms" to atMs)
        return "poolhouse/approval-waits/v1\n${canonical(body)}".toByteArray()
    }

    fun canonical(value: Any?): String = when (value) {
        null -> "null"
        is Boolean, is Int, is Long -> value.toString()
        is String -> quoted(value)
        is Map<*, *> -> value.entries.sortedBy { it.key as String }.joinToString(",", "{", "}") { "${quoted(it.key as String)}:${canonical(it.value)}" }
        is List<*> -> value.joinToString(",", "[", "]") { canonical(it) }
        else -> error("A signed value holds no ${value.javaClass.simpleName}.")
    }

    private fun quoted(text: String): String = buildString {
        append('"')
        for (c in text) when (c) {
            '"' -> append("\\\"")
            '\\' -> append("\\\\")
            '\n' -> append("\\n")
            '\r' -> append("\\r")
            '\t' -> append("\\t")
            '\b' -> append("\\b")
            '\u000c' -> append("\\f")
            else -> if (c < ' ') append("\\u%04x".format(c.code)) else append(c)
        }
        append('"')
    }
}
