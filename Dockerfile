# Étape 1 : compilation (amd64, arm64 et armv7)
FROM rust:1-slim-trixie AS build
WORKDIR /src
COPY . .
RUN cargo build --release --locked

# Étape 2 : image finale, sans compilateur
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=build /src/target/release/daikin2mqtt /usr/local/bin/daikin2mqtt
CMD ["daikin2mqtt", "config.json"]
