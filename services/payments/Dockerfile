# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# Base images are pinned by digest (multi-arch index, resolved 2026-12-22); bump tag and digest together.
FROM maven:3.10.2-eclipse-temurin-27@sha256:f290c21ed5f807f94c4d9cb4bfd7d73fa2be3b3905ee508130352935eea0e23f AS build
WORKDIR /build
COPY pom.xml .
RUN mvn -q -B dependency:go-offline
COPY src ./src
RUN mvn -q -B -DskipTests package

FROM eclipse-temurin:21-jre@sha256:29a28010cbba870b62ada5c495c258393aef8476c9ba886059de4901024bbd6b
ARG APP_VARIANT=stable
ENV APP_VARIANT=${APP_VARIANT}
# checksum = the asset digest GitHub publishes for the v2.26.1 release; the build fails if the download differs
ADD --checksum=sha256:cc4af5966ab72109cacc962ba3b9f99b3e88caf064c3144a451bcfe0f4950f19 https://github.com/open-telemetry/opentelemetry-java-instrumentation/releases/download/v2.26.1/opentelemetry-javaagent.jar /opt/otel/opentelemetry-javaagent.jar
# OS security updates newer than the pinned base (glibc, shadow), and no pebble: a Go
# service manager this image never runs, which only adds CVEs.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get -y upgrade && rm -rf /var/lib/apt/lists/* \
    && rm -f /usr/bin/pebble \
    && groupadd --gid 10001 app && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && chmod 0644 /opt/otel/opentelemetry-javaagent.jar
WORKDIR /app
COPY --from=build /build/target/payments.jar /app/payments.jar
USER 10001:10001
EXPOSE 8002
# MaxDirectMemorySize above the 512Mi container limit: the off-heap cache leak
# (INC-17) makes the kernel OOM-kill the container instead of the JVM throwing.
ENTRYPOINT ["java","-XX:MaxRAMPercentage=75","-XX:MaxDirectMemorySize=1g","-jar","/app/payments.jar"]
