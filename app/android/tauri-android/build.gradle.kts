// Tauri's Android library (the `tauri` crate's mobile/android sources, found by tauri.settings.gradle), built by this script: its own
// script uses the Kotlin options that the build's Kotlin no longer compiles. The sources are the crate's, unchanged.
plugins {
    id("com.android.library")
}

val sources = file(gradle.extra["tauriAndroidSources"] as String)

android {
    namespace = "app.tauri"
    compileSdk = 37
    buildToolsVersion = "36.0.0"
    defaultConfig {
        minSdk = 31
        consumerProguardFiles(sources.resolve("proguard-rules.pro"))
    }
    sourceSets["main"].apply {
        manifest.srcFile(sources.resolve("src/main/AndroidManifest.xml"))
        java.srcDir(sources.resolve("src/main/java"))
        kotlin.srcDir(sources.resolve("src/main/java"))
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures { buildConfig = true }
}

kotlin {
    compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) }
}

// What the crate's own script names.
dependencies {
    implementation("androidx.core:core-ktx:1.7.0")
    implementation("androidx.appcompat:appcompat:1.6.0")
    implementation("com.google.android.material:material:1.7.0")
    implementation("com.fasterxml.jackson.core:jackson-databind:2.15.3")
}
