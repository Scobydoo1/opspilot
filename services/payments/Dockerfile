FROM maven:3.9-eclipse-temurin-21 AS build
WORKDIR /build
COPY pom.xml .
RUN mvn -q -B dependency:go-offline
COPY src ./src
RUN mvn -q -B -DskipTests package

FROM eclipse-temurin:21-jre
ARG APP_VARIANT=stable
ENV APP_VARIANT=${APP_VARIANT}
ADD https://github.com/open-telemetry/opentelemetry-java-instrumentation/releases/download/v2.20.1/opentelemetry-javaagent.jar /opt/otel/opentelemetry-javaagent.jar
RUN groupadd --gid 10001 app && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && chmod 0644 /opt/otel/opentelemetry-javaagent.jar
WORKDIR /app
COPY --from=build /build/target/payments.jar /app/payments.jar
USER 10001:10001
EXPOSE 8002
# MaxDirectMemorySize above the 512Mi container limit: the off-heap cache leak
# (INC-17) makes the kernel OOM-kill the container instead of the JVM throwing.
ENTRYPOINT ["java","-XX:MaxRAMPercentage=75","-XX:MaxDirectMemorySize=1g","-jar","/app/payments.jar"]
