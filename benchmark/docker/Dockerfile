# Besu image built from the local distribution (./gradlew installDist), used by the benchmark
ARG BASE_IMAGE=eclipse-temurin:25-jre
FROM ${BASE_IMAGE}
COPY besu /opt/besu
ENTRYPOINT ["/opt/besu/bin/besu"]
