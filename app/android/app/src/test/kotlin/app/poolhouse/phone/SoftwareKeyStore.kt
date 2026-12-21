package app.poolhouse.phone

import android.security.keystore.KeyGenParameterSpec
import java.io.InputStream
import java.io.OutputStream
import java.security.Key
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.KeyPairGeneratorSpi
import java.security.KeyStoreSpi
import java.security.Provider
import java.security.PublicKey
import java.security.SecureRandom
import java.security.Security
import java.security.cert.Certificate
import java.security.spec.AlgorithmParameterSpec
import java.security.spec.ECGenParameterSpec
import java.util.Collections
import java.util.Date
import java.util.concurrent.ConcurrentHashMap

private const val NAME = "AndroidKeyStore"
private val held = ConcurrentHashMap<String, KeyPair>()

/**
 * The Android Keystore's place on the JVM, which has none: keys held in memory, for the screen tests only. It shows nothing about
 * how a phone guards a key, only what the app does with one.
 */
class SoftwareKeyStore : Provider(NAME, 1.0, "keys in memory, for tests") {
    init {
        put("KeyStore.$NAME", Store::class.java.name)
        put("KeyPairGenerator.EC", Generator::class.java.name)
    }

    class Generator : KeyPairGeneratorSpi() {
        private var alias = ""

        override fun initialize(keysize: Int, random: SecureRandom?) = throw UnsupportedOperationException()

        override fun initialize(params: AlgorithmParameterSpec, random: SecureRandom?) {
            alias = (params as KeyGenParameterSpec).keystoreAlias
        }

        override fun generateKeyPair(): KeyPair =
            KeyPairGenerator.getInstance("EC").apply { initialize(ECGenParameterSpec("secp256r1")) }.generateKeyPair().also { held[alias] = it }
    }

    class Store : KeyStoreSpi() {
        override fun engineGetKey(alias: String, password: CharArray?): Key? = held[alias]?.private

        override fun engineGetCertificate(alias: String): Certificate? = held[alias]?.let { pair ->
            object : Certificate("X.509") {
                override fun getEncoded(): ByteArray = pair.public.encoded
                override fun getPublicKey(): PublicKey = pair.public
                override fun verify(key: PublicKey?) = Unit
                override fun verify(key: PublicKey?, sigProvider: String?) = Unit
                override fun toString(): String = "certificate of a test key"
            }
        }

        override fun engineDeleteEntry(alias: String) {
            held.remove(alias)
        }

        override fun engineContainsAlias(alias: String): Boolean = held.containsKey(alias)
        override fun engineIsKeyEntry(alias: String): Boolean = held.containsKey(alias)
        override fun engineIsCertificateEntry(alias: String): Boolean = false
        override fun engineAliases() = Collections.enumeration(held.keys.toList())
        override fun engineSize(): Int = held.size
        override fun engineGetCertificateChain(alias: String): Array<Certificate>? = engineGetCertificate(alias)?.let { arrayOf(it) }
        override fun engineGetCertificateAlias(cert: Certificate): String? = null
        override fun engineGetCreationDate(alias: String): Date = Date()
        override fun engineSetKeyEntry(alias: String, key: Key, password: CharArray?, chain: Array<out Certificate>?) = throw UnsupportedOperationException()
        override fun engineSetKeyEntry(alias: String, key: ByteArray, chain: Array<out Certificate>?) = throw UnsupportedOperationException()
        override fun engineSetCertificateEntry(alias: String, cert: Certificate) = throw UnsupportedOperationException()
        override fun engineStore(stream: OutputStream?, password: CharArray?) = Unit
        override fun engineLoad(stream: InputStream?, password: CharArray?) = Unit
    }

    companion object {
        fun install() {
            held.clear()
            Security.removeProvider(NAME)
            Security.addProvider(SoftwareKeyStore())
        }

        fun remove() {
            held.clear()
            Security.removeProvider(NAME)
        }
    }
}
