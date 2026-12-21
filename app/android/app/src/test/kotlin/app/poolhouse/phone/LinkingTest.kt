package app.poolhouse.phone

import android.app.Application
import android.content.Intent
import android.net.Uri
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.junit4.v2.createEmptyComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.lifecycle.ViewModelProvider
import androidx.test.core.app.ActivityScenario
import androidx.test.core.app.ApplicationProvider
import app.poolhouse.core.SampleComputer
import app.poolhouse.phone.platform.KeystoreKey
import app.poolhouse.phone.platform.Prefs
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * Linking takes the person's word twice. A `poolhouse://link` address can be sent by any app or web page, so opening one only
 * asks; and however the code came, the link is kept only once the person says the words match.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], qualifiers = "w411dp-h915dp-420dpi")
class LinkingTest {
    @get:Rule
    val app = createEmptyComposeRule()

    private val context = ApplicationProvider.getApplicationContext<Application>()
    private lateinit var computer: SampleComputer
    private var activity: ActivityScenario<MainActivity>? = null

    @Before
    fun start() {
        SoftwareKeyStore.install()
        computer = SampleComputer()
    }

    @After
    fun stop() {
        onPrefs { it.link = null }
        activity?.close()
        computer.close()
        SoftwareKeyStore.remove()
    }

    /**
     * The preferences the screens write. They are read through the app's model: its factory keeps the first test's Application for
     * the whole run, so this test's own context may be another one.
     */
    private fun <T> onPrefs(read: (Prefs) -> T): T? {
        var result: T? = null
        activity?.onActivity { result = read(Prefs(ViewModelProvider(it)[PhoneViewModel::class.java].getApplication())) }
        return result
    }

    private fun kept() = onPrefs { it.link }

    private fun openTheLink() {
        val link = "poolhouse://link?v=1&pin=${computer.pin}&code=${computer.code}&at=127.0.0.1:${computer.port}&name=Sample%20computer"
        activity = ActivityScenario.launch(Intent(Intent.ACTION_VIEW, Uri.parse(link), context, MainActivity::class.java))
    }

    private fun button(text: String) = app.onNode(hasText(text))

    private fun count(text: String) = app.onAllNodesWithText(text, substring = true).fetchSemanticsNodes().size

    private fun absent(text: String) = app.onAllNodesWithText(text, substring = true).assertCountEquals(0)

    private fun waitFor(text: String) = app.waitUntil(20_000) { count(text) > 0 }

    @Test
    fun anOpenedLinkAsksFirstAndCanBeRefused() {
        openTheLink()
        button("Link this phone?").assertIsDisplayed()
        app.onAllNodesWithText("Sample computer", substring = true).onFirst().assertIsDisplayed()
        absent("Linking to")
        assertEquals(emptyList<String>(), computer.received.toList())

        button("Not now").performClick()
        app.waitForIdle()
        absent("Link this phone?")
        app.onNode(hasText("Chats") and isSelectable()).assertIsDisplayed()
        assertEquals(emptyList<String>(), computer.received.toList())
        assertNull(kept())
    }

    @Test
    fun anAcceptedLinkIsKeptOnlyOnceTheWordsMatch() {
        openTheLink()
        button("Link").performClick()
        waitFor("They match")
        assertNull(kept())

        button("They match").performClick()
        app.waitForIdle()
        assertEquals("ph-0123456789ab", kept()?.phone)
        assertNotNull(KeystoreKey.existing())
    }

    @Test
    fun wordsThatDifferKeepNothing() {
        activity = ActivityScenario.launch(MainActivity::class.java)
        app.onAllNodesWithText("Link a computer").onFirst().performScrollTo().performClick()
        button("Type the code instead").performScrollTo().performClick()
        app.onNode(hasSetTextAction() and hasText("Computer address")).performTextInput("127.0.0.1:${computer.port}")
        app.onNode(hasSetTextAction() and hasText("Code")).performTextInput(computer.code)
        button("Link").performScrollTo().performClick()
        waitFor("They match")
        assertNull(kept())

        button("They differ").performClick()
        app.waitForIdle()
        assertNull(kept())
        assertNull(KeystoreKey.existing())
        app.onAllNodesWithText("kept nothing", substring = true).onFirst().assertIsDisplayed()
    }
}
