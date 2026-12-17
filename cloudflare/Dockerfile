# Build for Cloudflare Containers with docker build --platform linux/amd64.
# Review this official Rust image digest when updating the toolchain.
FROM rust:1.100.1-bookworm@sha256:e8e9a26557403bec5a37ba8b0c3f57ec0992f984ade7dee820071ab418a86b85 AS build

RUN rustup target add x86_64-unknown-linux-musl \
    && cargo install cargo-auditable --locked --version '=0.7.8'
ENV CARGO_TARGET_X86_64_UNKNOWN_LINUX_MUSL_LINKER=rust-lld
WORKDIR /app
COPY Cargo.toml Cargo.lock ./
COPY src/ src/
COPY pages/ pages/
COPY fonts/ fonts/

# Keep the dependency inventory in the executable for Syft and Grype.
RUN cargo fetch --locked
RUN --network=none cargo auditable build --frozen --release --bin prod --target x86_64-unknown-linux-musl \
    && cargo test --frozen --release --bin prod --target x86_64-unknown-linux-musl

# Require a static executable with no interpreter and an embedded crate inventory.
RUN set -eu; \
    exe=target/x86_64-unknown-linux-musl/release/prod; \
    readelf -W -l -d "$exe" > /tmp/linkage; \
    readelf -W -S "$exe" > /tmp/sections; \
    if grep -Eq 'INTERP|NEEDED' /tmp/linkage; then \
        echo 'Unexpected runtime linker or shared library' >&2; exit 1; \
    fi; \
    grep -Fq '.dep-v0' /tmp/sections

FROM scratch
COPY --from=build --chmod=0555 /app/target/x86_64-unknown-linux-musl/release/prod /prod
COPY --from=build --chmod=0444 /app/fonts/*LICENSE* /licenses/
ENV HOST=0.0.0.0 PORT=8080 COOKIE_SECURE=1
EXPOSE 8080
USER 65532:65532
ENTRYPOINT ["/prod"]
