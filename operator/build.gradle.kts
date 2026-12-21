// The operator (docs/specs/operator.md): `./gradlew check` runs its tests, its static checks (Spotless with
// palantir-java-format, javac's -Xlint:all -Werror, Error Prone) and the check of the committed definitions (R21, R22,
// D19). Every version is in gradle/libs.versions.toml; the locks and gradle/verification-metadata.xml pin what resolves.
import net.ltgt.gradle.errorprone.errorprone

buildscript {
    // the plugins' classpath, locked in buildscript-gradle.lockfile
    configurations.classpath {
        resolutionStrategy.activateDependencyLocking()
    }
}

plugins {
    java
    jacoco
    application
    alias(libs.plugins.spotless)
    alias(libs.plugins.errorprone)
}

// Google's mirror of Maven Central first, then Maven Central for what the mirror doesn't have yet (D20)
repositories {
    maven("https://maven-central.storage-download.googleapis.com/maven2/")
    mavenCentral()
}

// every configuration, locked in gradle.lockfile
dependencyLocking {
    lockAllConfigurations()
}

// the runnable distribution (operator R21): `installDist` writes build/install/operator/lib/, the operator's jar and its
// libraries, which operator/Dockerfile copies into the image and starts with `java -cp`, not with the plugin's script
application {
    mainClass = "io.crichter.shibuiruntime.operator.Main"
}

// fabric8's CRD generator (operator D16, R22), run from its CLI on the operator's own classpath, so the definitions are
// generated with the fabric8 the operator runs on
val crdGenerator = configurations.create("crdGenerator") {
    extendsFrom(configurations.runtimeClasspath.get())
}

// jsonschema2pojo, which writes the sync call's, the run call's, the playbook call's and the workspace call's classes
// from their JSON Schemas (operator R22)
val syncCallGenerator = configurations.create("syncCallGenerator")

dependencies {
    implementation(libs.josdk)
    implementation(libs.fabric8.generator.annotations)
    // the log lines' backend: INFO and above, to stderr, the pod's log
    runtimeOnly(libs.slf4j.simple)
    crdGenerator(libs.crd.generator.cli)
    syncCallGenerator(libs.jsonschema2pojo.cli)
    errorprone(libs.errorprone.core)
    testImplementation(libs.kubernetes.server.mock)
    testImplementation(libs.junit.jupiter)
    testRuntimeOnly(libs.junit.platform.launcher)
}

// The classes of the sync call, from M9 the run call, from M10 the playbook call and from M12 the workspace call
// (operator R22, contracts R19, R22 to R24): generated at build time from the JSON Schemas `make schemas` writes, never
// committed, and compiled in a source set of their own, outside Spotless, Error Prone and -Werror
val syncCallSchemas = layout.projectDirectory.dir("../docs/specs/schemas")
val syncCallDir = layout.buildDirectory.dir("generated/sources/syncCall/java")

val generateSyncCall = tasks.register<JavaExec>("generateSyncCall") {
    description =
        "Generates the sync call's, the run call's, the playbook call's and the workspace call's classes from" +
            " docs/specs/schemas/ (operator R22)."
    classpath = syncCallGenerator
    mainClass = "org.jsonschema2pojo.cli.Jsonschema2PojoCLI"
    maxHeapSize = "256m"
    // job-outcome's class reads the worker's termination message (operator D21, R22); run-observed's and run-answer's
    // are the run call's (M9, operator R27, contracts R22); playbook-observed's and playbook-answer's the playbook
    // call's (M10, operator R34, contracts R23); workspace-observed's and workspace-answer's the workspace call's (M12,
    // operator R39, contracts R24)
    val schemas =
        listOf(
            "job-observed.schema.json",
            "job-observed-answer.schema.json",
            "job-outcome.schema.json",
            "run-observed.schema.json",
            "run-answer.schema.json",
            "playbook-observed.schema.json",
            "playbook-answer.schema.json",
            "workspace-observed.schema.json",
            "workspace-answer.schema.json",
        ).map { syncCallSchemas.file(it) }
    inputs.files(schemas)
    outputs.dir(syncCallDir)
    argumentProviders.add(
        CommandLineArgumentProvider {
            schemas.flatMap { listOf("--source", it.asFile.path) } +
                listOf(
                    "--target",
                    syncCallDir.get().asFile.path,
                    "--remove-old-output",
                    "--package",
                    "io.crichter.shibuiruntime.operator.sync",
                    "--use-title-as-classname",
                    // every generated class keeps the fields its schema doesn't name in a map (the CLI's default,
                    // unlike the Maven plugin's, drops them), so RunAnswer's class keeps `job`, an object without
                    // fields in its schema, whole (contracts R22); RunReply still takes each `job` from the answer's
                    // JSON tree. PlaybookObserved's `files`, an object whose values are strings in its schema, gets a
                    // class of its own, Files, whose map carries each file name with its text (contracts R23). The sync
                    // call's classes get the map too, which writes nothing while empty, so their JSON is unchanged
                    "--enable-additional-properties",
                    "--annotation-style",
                    "JACKSON3",
                    "--target-version",
                    "25",
                )
        },
    )
}

val syncCall = sourceSets.create("syncCall") {
    java.srcDir(generateSyncCall)
}

configurations[syncCall.implementationConfigurationName].extendsFrom(configurations.implementation.get())

// main compiles against them, and its output holds their classes, so its tests, the CRD generator and anything built
// from main's output have them
sourceSets.main {
    compileClasspath += syncCall.output
    output.dir(mapOf("builtBy" to tasks.named(syncCall.compileJavaTaskName)), syncCall.java.destinationDirectory)
}

// the tests compile against them too: Gradle gives them main's output already, but the IDE makes each source set a
// module and doesn't read main's extra output dir, so the test module needs its own dependency on them
sourceSets.test {
    compileClasspath += syncCall.output
}

// Java 25 (operator D16, R21), from the JDK of JAVA_HOME/PATH; javac forks for Error Prone, with a heap that keeps the
// build within a job's 2 GiB (gradle.properties)
tasks.withType<JavaCompile>().configureEach {
    options.release = 25
    options.encoding = "UTF-8"
    options.forkOptions.memoryMaximumSize = "384m"
}

tasks.compileJava { options.compilerArgs.addAll(listOf("-Xlint:all", "-Werror")) }

tasks.compileTestJava { options.compilerArgs.addAll(listOf("-Xlint:all", "-Werror")) }

tasks.named<JavaCompile>("compileSyncCallJava") { options.errorprone.enabled = false }

spotless {
    java {
        target("src/**/*.java")
        palantirJavaFormat(libs.versions.palantir.java.format.get())
    }
}

tasks.test {
    useJUnitPlatform()
    maxHeapSize = "256m"
}

// a coverage report, build/reports/jacoco/, with no threshold
jacoco {
    toolVersion = libs.versions.jacoco.get()
}

tasks.jacocoTestReport { dependsOn(tasks.test) }

tasks.check { dependsOn(tasks.jacocoTestReport) }

// The definitions of FactoryJob, JobResult (operator R22, D24), PlaybookRun and RunMessage (D27, M9), Playbook (D32,
// M10) and Workspace (D37, M12): generated into build/crd/, written into the chart by `make operator-crd` (writeCrd),
// and checked against the committed files by `./gradlew check` (checkCrd)
val crdFiles =
    listOf(
        "factoryjobs.shibui-runtime.crichter.io-v1.yml",
        "jobresults.shibui-runtime.crichter.io-v1.yml",
        "playbookruns.shibui-runtime.crichter.io-v1.yml",
        "runmessages.shibui-runtime.crichter.io-v1.yml",
        "playbooks.shibui-runtime.crichter.io-v1.yml",
        "workspaces.shibui-runtime.crichter.io-v1.yml",
    )
val crdDir = layout.buildDirectory.dir("crd")
val chartCrds = layout.projectDirectory.dir("../charts/factory/crds")

val generateCrd = tasks.register<JavaExec>("generateCrd") {
    description =
        "Generates the definitions of FactoryJob, JobResult, PlaybookRun, RunMessage, Playbook and Workspace into" +
            " build/crd/ (operator R22)."
    classpath = crdGenerator + sourceSets.main.get().output
    mainClass = "io.fabric8.crd.generator.cli.CRDGeneratorCLI"
    maxHeapSize = "256m"
    outputs.dir(crdDir)
    doFirst { delete(crdDir) }
    argumentProviders.add(
        CommandLineArgumentProvider {
            listOf(
                "--output-dir",
                crdDir.get().asFile.path,
                "io.crichter.shibuiruntime.operator.resource.FactoryJob",
                "io.crichter.shibuiruntime.operator.resource.JobResult",
                "io.crichter.shibuiruntime.operator.resource.PlaybookRun",
                "io.crichter.shibuiruntime.operator.resource.RunMessage",
                "io.crichter.shibuiruntime.operator.resource.Playbook",
                "io.crichter.shibuiruntime.operator.resource.Workspace",
            )
        },
    )
}

val checkCrd = tasks.register("checkCrd") {
    description = "Fails when a committed definition isn't the generated one (operator R22)."
    group = LifecycleBasePlugin.VERIFICATION_GROUP
    val generated = crdDir.map { dir -> crdFiles.map { dir.file(it).asFile } }
    val committed = crdFiles.map { chartCrds.file(it).asFile }
    inputs.files(generateCrd)
    doLast {
        val stale = crdFiles.indices.filter {
            !committed[it].isFile || !generated.get()[it].readBytes().contentEquals(committed[it].readBytes())
        }.map { "charts/factory/crds/${crdFiles[it]}" }
        if (stale.isNotEmpty()) {
            throw GradleException("${stale.joinToString()} stale or missing: run `make operator-crd` (operator R22)")
        }
    }
}

tasks.check { dependsOn(checkCrd) }

tasks.register<Copy>("writeCrd") {
    description = "Writes the definitions into charts/factory/crds/ (operator R22, `make operator-crd`)."
    from(generateCrd)
    into(chartCrds)
}
