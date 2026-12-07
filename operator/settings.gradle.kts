// The operator (docs/specs/operator.md): one Gradle project; every version is in gradle/libs.versions.toml (R21)

// The plugins (D20): their markers only from the Gradle Plugin Portal, which writes its own (Maven Central's copy of
// Spotless's marker differs from the one gradle/verification-metadata.xml pins); the plugins and their libraries from
// Google's mirror of Maven Central first, then from the Portal, which redirects to Maven Central what it doesn't host
pluginManagement {
    repositories {
        exclusiveContent {
            forRepository { gradlePluginPortal() }
            filter { includeModuleByRegex(".*", ".*\\.gradle\\.plugin") }
        }
        maven("https://maven-central.storage-download.googleapis.com/maven2/")
        gradlePluginPortal()
    }
}

rootProject.name = "operator"
