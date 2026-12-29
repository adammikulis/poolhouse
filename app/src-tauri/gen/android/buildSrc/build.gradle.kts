plugins {
    `kotlin-dsl`
}

gradlePlugin {
    plugins {
        create("rust") {
            id = "rust"
            implementationClass = "RustPlugin"
        }
    }
}

repositories {
    google()
    mavenCentral()
}

// The one place the build's Android and Kotlin plugins are put on the classpath, at the catalog's versions.
dependencies {
    compileOnly(gradleApi())
    implementation(libs.android.gradle)
    implementation(libs.kotlin.gradle)
    implementation(libs.kotlin.serialization.gradle)
}
