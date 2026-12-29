// Shared, JVM-testable core of the native Android client.
//
// This module has no Android framework dependency: it is a plain Kotlin/JVM
// library using only the Kotlin standard library, kotlinx.serialization,
// kotlinx.coroutines and java.net for HTTP. As a result the whole client core
// (configuration, identity/cookie rules, API client, models, approval and P4
// control planning, task list/detail orchestration and UI-agnostic state) is
// exercised by ordinary JVM unit tests.
plugins {
    id("org.jetbrains.kotlin.jvm")
    id("org.jetbrains.kotlin.plugin.serialization")
    `java-library`
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
        freeCompilerArgs.add("-Xjdk-release=17")
    }
}

dependencies {
    // JSON: standard Kotlin serialization (JetBrains). No network/HTTP library
    // is added; java.net.HttpURLConnection in the JDK/Android runtime is used.
    api("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")
    // Coroutines are already required by AndroidX; the core uses them for the
    // suspend API surface so the same code runs on Android and on the JVM.
    api("org.jetbrains.kotlinx:kotlinx-coroutines-core:1.9.0")

    testImplementation(kotlin("test-junit"))
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.9.0")
}

tasks.test {
    // Opt-in live dev-stack verification: forward the documented variables from
    // the Gradle invocation (project properties or environment) to the test JVM.
    // Without them LiveDevStackIntegrationTest is skipped via JUnit assume.
    listOf(
        "AC_ANDROID_LIVE_BASE_URL",
        "AC_ANDROID_LIVE_COORDINATOR_URL",
        "AC_ANDROID_LIVE_PROJECT",
        "AC_ANDROID_LIVE_ACTOR",
        "AC_ANDROID_LIVE_NODE_ID",
        "AC_ANDROID_LIVE_CAPABILITY_REF",
        "AC_ANDROID_LIVE_NODE_TOKEN",
    ).forEach { name ->
        val value = providers.gradleProperty(name).orNull ?: System.getenv(name)
        if (!value.isNullOrBlank()) environment(name, value)
    }
    testLogging {
        events("passed", "skipped", "failed")
        showStandardStreams = true
        exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
    }
}
