# Stage 1: Build Rust application
FROM rust:1-trixie AS build

WORKDIR /app

COPY Cargo.toml Cargo.lock ./
COPY src/ src/
COPY pages/ pages/
COPY fonts/ fonts/

RUN cargo build --locked --release --bin prod

# Stage 2: Production runtime
FROM gcr.io/distroless/cc-debian13:nonroot

COPY --from=build /app/target/release/prod /prod
COPY --from=build /app/fonts/*LICENSE* /licenses/

ENV HOST=0.0.0.0
ENV PORT=8080
ENV COOKIE_SECURE=1

EXPOSE 8080

USER 65532:65532

ENTRYPOINT ["/prod"]
