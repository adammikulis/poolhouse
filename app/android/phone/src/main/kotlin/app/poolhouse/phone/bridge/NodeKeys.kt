package app.poolhouse.phone.bridge

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.security.keystore.StrongBoxUnavailableException
import java.io.File
import java.security.KeyStore
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

private const val STORE = "AndroidKeyStore"
private const val ALIAS = "poolhouse.node"
private const val CIPHER = "AES/GCM/NoPadding"
private const val IV_BYTES = 12

/**
 * The secrets of the phone's node and daemon: 32 random bytes each, kept in the app's files (never backed up) sealed with an AES-256 key
 * of Android Keystore, in StrongBox where the phone has it, which never leaves the Keystore. A sealed secret that no longer opens is an
 * error and never a reason to make another: the node would be a different device.
 */
object NodeKeys {
    /** The secret called `name`, made the first time. */
    @Synchronized
    fun secret(context: Context, name: String): ByteArray {
        val folder = File(context.noBackupFilesDir, "keys").apply { mkdirs() }
        val kept = File(folder, name)
        if (kept.exists()) return open(name, kept.readBytes())
        val made = ByteArray(32).also { SecureRandom().nextBytes(it) }
        val draft = File(folder, "$name.new")
        draft.writeBytes(seal(name, made))
        check(draft.renameTo(kept)) { "The phone could not keep its $name key." }
        return made
    }

    private fun held(): SecretKey? = KeyStore.getInstance(STORE).apply { load(null) }.getKey(ALIAS, null) as? SecretKey

    private fun seal(name: String, plain: ByteArray): ByteArray {
        val key = held() ?: try {
            generate(strongBox = true)
        } catch (unavailable: StrongBoxUnavailableException) {
            generate(strongBox = false)
        }
        val cipher = Cipher.getInstance(CIPHER).apply {
            init(Cipher.ENCRYPT_MODE, key)
            updateAAD(name.toByteArray())
        }
        return cipher.iv + cipher.doFinal(plain)
    }

    private fun open(name: String, sealed: ByteArray): ByteArray {
        val key = checkNotNull(held()) { "The phone's Keystore no longer holds the key of this node. Clear the app's storage to start over." }
        return Cipher.getInstance(CIPHER).run {
            init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, sealed, 0, IV_BYTES))
            updateAAD(name.toByteArray())
            doFinal(sealed, IV_BYTES, sealed.size - IV_BYTES)
        }
    }

    private fun generate(strongBox: Boolean): SecretKey = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, STORE).run {
        init(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .setIsStrongBoxBacked(strongBox)
                .build(),
        )
        generateKey()
    }
}
