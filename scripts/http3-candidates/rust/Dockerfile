FROM rust:1.95.0-alpine@sha256:606fd313a0f49743ee2a7bd49a0914bab7deedb12791f3a846a34a4711db7ed2 AS rust_build
RUN apk add --no-cache build-base cmake perl
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY src/ ./src/
RUN cargo build --locked --release

FROM scratch
COPY --from=rust_build /src/target/release/app-engine-h3-rust-lab /usr/local/bin/app-engine-h3-rust-lab
ENTRYPOINT ["/usr/local/bin/app-engine-h3-rust-lab"]
