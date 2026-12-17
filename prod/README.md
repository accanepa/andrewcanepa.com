# Rust application

[Project overview](../README.md) · [Application source](src/main.rs) · [Verification renderer](src/captcha.rs) · [Release workflow](../.github/workflows/rust.yml)

This directory contains the native Rust service that runs in Cloudflare Containers. Axum handles HTTP requests, Tokio runs the service, and Rust generates the animated verification image. The build embeds both [HTML pages](pages/) and the [fonts](fonts/) in the executable.

## Start the server

Run these commands from the `prod` directory. Use [stable Rust](https://rustup.rs/) and a native linker. The [manifest](Cargo.toml) declares Rust 1.85 as the minimum. On Windows, install the Visual Studio C++ build tools if Rustup prompts you.

```sh
cargo run --release --locked
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The first build downloads dependencies. Cargo uses the versions in [Cargo.lock](Cargo.lock).

### Automatic reload

The optional Python helpers require Python 3.10 or newer and use only its standard library. Run them from `prod` with `python` or `python3`, depending on your installation.

```sh
python setup.py
python run.py
```

[setup.py](setup.py) fetches dependencies, builds the release binary, and runs the tests. [run.py](run.py) rebuilds and restarts the Rust service when the source, pages, fonts, or Cargo configuration change. [tools.py](tools.py) locates Cargo and the compiled binary.

Use `python run.py --no-reload` to disable the watcher. The separate [FastAPI prototype](../poc/) has its own Python dependencies.

## Configuration

The compiled service reads these environment variables. Command line options take precedence where available.

| Variable | Default | Purpose |
| --- | --- | --- |
| `HOST` | `127.0.0.1` | Bind address. Override with `--host`. |
| `PORT` | `8000` | Listening port. Override with `--port`. |
| `CAPTCHA_DIFFICULTY` | `motion` | Select `motion`, `balanced`, or `advanced` with `--difficulty`. |
| `COOKIE_SECURE` | Unset | Set to `1` to require secure transport for the session cookie. The production image sets this automatically. |

This example changes the local port and keeps the default loopback address.

```sh
cargo run --release --locked -- --port 8080
```

When using the Python launcher, pass `--host` and `--port` directly to the launcher. It supplies its own defaults for those options.

## Editing the pages

[challenge.html](pages/challenge.html) is a server template. Keep `$code_length`, `$ttl_seconds`, and `$status_message` intact. The Rust handler supplies these values and accepts the form field named `answer`. Keep error messages under server control because the template inserts the status as HTML.

[content.html](pages/content.html) contains the portfolio. The server computes the allowed script hash from its embedded script. Rebuild after editing either page. Opening a template directly in a browser skips rendering and session creation.

## Run the Rust checks

Install the rustfmt and Clippy components if your toolchain does not include them. These commands mirror the Rust checks in GitHub Actions.

```sh
cargo test --workspace --release --locked --no-fail-fast
cargo build --workspace --release --locked
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --release --locked -- -D warnings
```

The tests cover template rendering, animation output, session expiry, challenge reuse, and access to the portfolio. After a template edit, also check the form at a narrow screen width and navigate it with the keyboard.

## Production deployment

The [Dockerfile](../cloudflare/Dockerfile) uses this directory as its build context. To reproduce the Linux image build, run the following command from the **repository root** with Docker available.

```sh
docker build --pull --platform linux/amd64 -f cloudflare/Dockerfile -t canepa-portfolio:local prod
```

The build checks that the executable is statically linked and contains a Rust dependency inventory. The final image starts from `scratch`, listens on port 8080, and runs as a nonroot user.

The [Worker](../cloudflare/worker.mjs) enforces HTTPS on the public route. The container listens for HTTP on an internal connection. Session data belongs to one Rust process and disappears when that process exits.

For a deployment, the [workflow](../.github/workflows/rust.yml) uses the GitHub `production` environment. Supply `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` through GitHub Actions secrets. Keep credential values out of the repository. Review the [custom domain](../cloudflare/config.json) before deploying a fork.

A push to `main` can deploy even when only documentation changes. The [deployment script](../cloudflare/deploy.sh) expects the image and Wrangler installation prepared by the workflow. It generates `wrangler.json` from [config.json](../cloudflare/config.json) and pins the image by digest.

## Font licenses

The distribution includes the [DejaVu license](fonts/DejaVu-LICENSE.txt) and [Liberation license](fonts/Liberation-LICENSE.txt).
