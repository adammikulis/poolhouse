// The phone's app: Tauri's Android project (:app, :tauri-android and the plugins, from tauri.settings.gradle, which the Tauri command
// line writes), the phone's plugin (app/android/phone), the protocol and state in plain Kotlin (:core) and the model on the phone (:llm).
pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
    }
}

rootProject.name = "poolhouse-android"

include(":core", ":llm")
if (file("tauri.settings.gradle").exists()) include(":app")
project(":core").projectDir = file("../../../android/core")
project(":llm").projectDir = file("../../../android/llm")

// Written by the Tauri command line when it builds the app; the checks of :core and :llm run without it.
if (file("tauri.settings.gradle").exists()) {
    apply(from = "tauri.settings.gradle")
    // Tauri's Android library is built by app/android/tauri-android from the crate's own sources.
    val tauri = project(":tauri-android")
    gradle.extra["tauriAndroidSources"] = tauri.projectDir.path
    tauri.projectDir = file("../../../android/tauri-android")
}
