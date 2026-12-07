# The operator's image (docs/specs/operator.md R21): `make operator-build`, with the repository's root as the context.
# The build reads only operator/ and docs/specs/schemas/ (operator/Dockerfile.dockerignore, BuildKit's ignore file of
# this Dockerfile). TEMURIN_VERSION is the root Dockerfile's JDK_VERSION with its `+` written `_`, the tag of Eclipse
# Temurin's images: an upgrade of the JDK changes it with the root Dockerfile's and the workflow's (worker D44)
ARG TEMURIN_VERSION=25.0.5.1_2

# The runnable distribution, without the tests, which CI's job `operator` runs: the operator's jar and its libraries,
# at the locks' versions, checked against gradle/verification-metadata.xml
FROM eclipse-temurin:${TEMURIN_VERSION}-jdk-noble AS build
COPY operator /src/operator
COPY docs/specs/schemas /src/docs/specs/schemas
WORKDIR /src/operator
RUN ./gradlew installDist

# A JRE and the distribution's libraries, run as the user `operator`, uid and gid 10001, written as numbers, so that a
# pod with runAsNonRoot and no runAsUser (Pod Security's restricted level) starts it (Dec 7 2026). The base image's empty
# system group `operator` (gid 37, which no file of the image has) makes way for the dedicated one. The files are root's
# and readable by all; the process writes nothing but the JVM's files in /tmp, and listens on 8080
FROM eclipse-temurin:${TEMURIN_VERSION}-jre-noble
RUN groupdel operator && \
    groupadd --gid 10001 operator && \
    useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin operator
COPY --from=build /src/operator/build/install/operator/lib /opt/operator/lib
USER 10001:10001
ENTRYPOINT ["java", "-cp", "/opt/operator/lib/*", "io.crichter.shibuiruntime.operator.Main"]
