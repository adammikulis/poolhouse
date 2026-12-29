import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("org.jetbrains.kotlin.jvm")
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

kotlin {
    compilerOptions { jvmTarget.set(JvmTarget.JVM_17) }
}

dependencies {
    implementation(libs.zxing.core)
    testImplementation(libs.junit)
    testImplementation(libs.serialization.json)
}

tasks.test {
    // The QR symbols are read from the repository, so the phone and the page's encoder are held to the same ones.
    systemProperty("poolhouse.root", projectDir.resolve("../../..").canonicalPath)
    testLogging { events("failed") }
}
