package app.poolhouse.phone.bridge

import android.content.res.AssetManager
import android.util.Base64
import java.io.File
import java.security.KeyStore
import java.security.cert.X509Certificate
import java.util.zip.ZipInputStream

/** The Python the app carries (`app/android/python_bundle.py`), put where the interpreter reads it. */
object NodeBundle {
    /**
     * The folder holding this build's standard library and packages, unpacked the first time from the app's `python.zip`, its compiled
     * modules read-only (Android loads no code that can be written). Folders of other builds are removed.
     */
    fun python(files: File, assets: AssetManager): File {
        val digest = assets.open("python.digest").bufferedReader().use { it.readText().trim() }
        val all = File(files, "python")
        val home = File(all, digest)
        val whole = File(home, ".complete")
        if (!whole.exists()) {
            home.deleteRecursively()
            check(home.mkdirs()) { "The phone could not make the folder of its Python." }
            val inside = home.canonicalPath + File.separator
            ZipInputStream(assets.open("python.zip").buffered()).use { zip ->
                while (true) {
                    val entry = zip.nextEntry ?: break
                    val file = File(home, entry.name)
                    check(file.canonicalPath.startsWith(inside)) { "The app's Python names a file outside its folder." }
                    file.parentFile?.mkdirs()
                    file.outputStream().use { zip.copyTo(it) }
                    if (file.name.endsWith(".so")) file.setReadOnly()
                }
            }
            whole.createNewFile()
        }
        all.listFiles()?.filter { it != home }?.forEach { it.deleteRecursively() }
        return home
    }

    /**
     * The certificate authorities this phone trusts, as the one PEM file OpenSSL reads: Android keeps them where the Python's OpenSSL
     * does not look, so without this file the daemon could open no `https` address.
     */
    fun authorities(files: File): File {
        val store = KeyStore.getInstance("AndroidCAStore").apply { load(null) }
        val pem = File(files, "authorities.pem")
        pem.bufferedWriter().use { out ->
            for (alias in store.aliases().asSequence().filter { it.startsWith("system:") }) {
                val certificate = store.getCertificate(alias) as? X509Certificate ?: continue
                out.write("-----BEGIN CERTIFICATE-----\n")
                out.write(Base64.encodeToString(certificate.encoded, Base64.DEFAULT))
                out.write("-----END CERTIFICATE-----\n")
            }
        }
        return pem
    }
}
