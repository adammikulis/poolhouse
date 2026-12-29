// The phone's plugin (Kotlin half of app/poolhouse-phone): the Tauri command line includes it as :tauri-plugin-poolhouse-phone.
plugins {
    id("com.android.library")
}

android {
    namespace = "app.poolhouse.phone.bridge"
    compileSdk = 37
    buildToolsVersion = "36.0.0"
    defaultConfig { minSdk = 31 }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) }
}

dependencies {
    implementation(project(":tauri-android"))
    implementation(project(":core"))
    implementation(project(":llm"))
    implementation(libs.coroutines.android)
}
