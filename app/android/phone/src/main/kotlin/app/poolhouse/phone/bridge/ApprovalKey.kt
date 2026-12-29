package app.poolhouse.phone.bridge

import android.app.Activity
import android.app.KeyguardManager
import android.hardware.biometrics.BiometricManager.Authenticators
import android.hardware.biometrics.BiometricPrompt
import android.os.CancellationSignal
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.security.keystore.StrongBoxUnavailableException
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.PrivateKey
import java.security.Signature
import java.security.interfaces.ECPublicKey
import java.security.spec.ECGenParameterSpec

private const val STORE = "AndroidKeyStore"
private const val ALIAS = "poolhouse.approval"
private const val UNLOCKS = Authenticators.BIOMETRIC_STRONG or Authenticators.DEVICE_CREDENTIAL

private fun hex(bytes: ByteArray) = bytes.joinToString("") { "%02x".format(it) }

/**
 * The key that answers the requests of the person's computers: P-256 in Android Keystore (StrongBox where the phone has it), which signs
 * only after the person unlocks Android's own prompt, once for each signature. The prompt shows what is signed.
 */
object ApprovalKey {
    private fun store() = KeyStore.getInstance(STORE).apply { load(null) }

    /** The public point as the node reads it: `04` and both coordinates in hex. Null before a first key was made. */
    fun public(): String? {
        val key = store().getCertificate(ALIAS)?.publicKey as? ECPublicKey ?: return null
        fun coordinate(value: java.math.BigInteger) = hex(value.toByteArray()).takeLast(64).padStart(64, '0')
        return "04" + coordinate(key.w.affineX) + coordinate(key.w.affineY)
    }

    /** The name the node knows the key by. */
    fun fingerprint(public: String): String =
        hex(MessageDigest.getInstance("SHA-256").digest(public.chunked(2).map { it.toInt(16).toByte() }.toByteArray()))

    /** The public point, of a key made now when there is none. */
    fun made(activity: Activity): String {
        public()?.let { return it }
        check(activity.getSystemService(KeyguardManager::class.java).isDeviceSecure) {
            "Set a screen lock on this phone first: approving needs the phone unlocked."
        }
        try {
            generate(strongBox = true)
        } catch (unavailable: StrongBoxUnavailableException) {
            generate(strongBox = false)
        }
        return checkNotNull(public()) { "The phone could not make its approval key." }
    }

    private fun generate(strongBox: Boolean) {
        KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, STORE).run {
            initialize(
                KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_SIGN)
                    .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
                    .setDigests(KeyProperties.DIGEST_SHA256)
                    .setUserAuthenticationRequired(true)
                    .setUserAuthenticationParameters(0, KeyProperties.AUTH_BIOMETRIC_STRONG or KeyProperties.AUTH_DEVICE_CREDENTIAL)
                    .setInvalidatedByBiometricEnrollment(false)
                    .setUnlockedDeviceRequired(true)
                    .setIsStrongBoxBacked(strongBox)
                    .build(),
            )
            generateKeyPair()
        }
    }

    /** Show `text` in Android's own prompt and, once the person unlocks it, sign `bytes`; `done` gets the signature in hex, or why none. */
    fun sign(activity: Activity, title: String, text: String, bytes: ByteArray, done: (String?, String?) -> Unit) {
        val signature = Signature.getInstance("SHA256withECDSA")
        signature.initSign(store().getKey(ALIAS, null) as PrivateKey)
        val prompt = BiometricPrompt.Builder(activity).setTitle(title).setDescription(text).setAllowedAuthenticators(UNLOCKS).build()
        val answered = object : BiometricPrompt.AuthenticationCallback() {
            override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                try {
                    val held = checkNotNull(result.cryptoObject.signature)
                    held.update(bytes)
                    done(hex(held.sign()), null)
                } catch (error: Exception) {
                    done(null, error.message ?: "The phone could not sign.")
                }
            }

            override fun onAuthenticationError(code: Int, message: CharSequence) = done(null, "Nothing was signed: $message")
        }
        activity.runOnUiThread {
            prompt.authenticate(BiometricPrompt.CryptoObject(signature), CancellationSignal(), activity.mainExecutor, answered)
        }
    }
}
