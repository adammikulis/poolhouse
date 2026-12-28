package app.poolhouse.llm.android

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class DownloadStartTest {
    // Android starts the service after the call that asked for it, and the screen asks for the state in between.
    @Test fun aDownloadIsSaidToRunBeforeAndroidHasStartedItsService() {
        var said: DownloadState? = null
        DownloadService.start("canned-model") { said = DownloadService.state.value }
        assertEquals(DownloadState("canned-model", 0, true), said)
    }

    @Test fun aServiceAndroidRefusesToStartLeavesNoDownloadSaidToRun() {
        val before = DownloadService.state.value
        assertThrows(IllegalStateException::class.java) { DownloadService.start("canned-refused") { error("canned refusal") } }
        assertEquals(before, DownloadService.state.value)
    }
}
