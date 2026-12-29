import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("rust")
}

// The app's version is the product's, read from pyproject.toml, so a build updates the app an earlier build installed.
val productVersion: String = Regex("(?m)^version = \"([^\"]+)\"")
    .find(rootProject.projectDir.resolve("../../../../pyproject.toml").readText())!!.groupValues[1]
val versionNumbers: List<Int> = productVersion.split('.', '-').take(3).map { part -> part.takeWhile { it.isDigit() }.toIntOrNull() ?: 0 }

android {
    compileSdk = 37
    namespace = "app.poolhouse.phone"
    defaultConfig {
        applicationId = "app.poolhouse.phone"
        minSdk = 31
        targetSdk = 37
        versionName = productVersion
        versionCode = versionNumbers[0] * 1_000_000 + versionNumbers[1] * 1_000 + versionNumbers[2]
    }
    // A release is signed with the preview key when one is named; a debug build with the build's own debug key
    // (ANDROID_USER_HOME, app/android/build.py), so a later build updates the app it installed.
    val keystore = System.getenv("ANDROID_SIGNING_STORE")
    signingConfigs {
        if (keystore != null) {
            create("preview") {
                storeFile = file(keystore)
                storePassword = System.getenv("ANDROID_SIGNING_PASSWORD")
                keyAlias = "poolhouse-preview"
                keyPassword = System.getenv("ANDROID_SIGNING_PASSWORD")
            }
        }
    }
    buildTypes {
        getByName("debug") {
            isDebuggable = true
            isJniDebuggable = true
            isMinifyEnabled = false
            packaging {
                jniLibs.keepDebugSymbols.add("*/arm64-v8a/*.so")
                jniLibs.keepDebugSymbols.add("*/armeabi-v7a/*.so")
                jniLibs.keepDebugSymbols.add("*/x86/*.so")
                jniLibs.keepDebugSymbols.add("*/x86_64/*.so")
            }
        }
        getByName("release") {
            if (keystore != null) signingConfig = signingConfigs.getByName("preview")
            optimization {
               enable = true
            }
            proguardFiles(
                *fileTree(".") {
                  include("**/*.pro")
                  exclude("build/**")
                }.files.toTypedArray()
            )
        }
    }
    // The Python the phone's daemon runs and its interpreter (app/android/python_bundle.py, which app/android/build.py runs first).
    // The interpreter is a program, which Android runs only from the folder it unpacks the package's libraries into.
    sourceSets.getByName("main") {
        assets.srcDir("src/python/assets")
        jniLibs.srcDir("src/python/jniLibs")
    }
    packaging { jniLibs.useLegacyPackaging = true }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures {
        buildConfig = true
    }
}

kotlin {
    compilerOptions {
        jvmTarget = JvmTarget.JVM_17
    }
}

rust {
    rootDirRel = "../../../"
}

dependencies {
    implementation("androidx.webkit:webkit:1.14.0")
    implementation("androidx.appcompat:appcompat:1.7.1")
    implementation("androidx.activity:activity-ktx:1.10.1")
    implementation("com.google.android.material:material:1.12.0")
    // The model on the phone: its services and provider are in its manifest.
    implementation(project(":llm"))
    implementation("androidx.lifecycle:lifecycle-process:2.10.0")
}

apply(from = file("tauri.build.gradle.kts"))
