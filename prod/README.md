# prod

Native Rust port of Andrew Canepa's final CAPTCHA protected FastAPI proof of concept. Axum serves the same human verification workflow, and all CAPTCHA generation, session management, HTTP routing and verification run in Rust. Python is only used for the local setup and launch scripts.

## Prerequisites

* Stable Rust and Cargo (Rust 1.85 or newer). Install from <https://rustup.rs/>.
* Python 3.10 or newer for the convenience scripts. No Python packages or virtual environment are needed.
* A native C/C++ linker supported by Rust. Windows users should install the Visual Studio C++ build tools if Rustup requests them.
* Internet access during the first Cargo dependency download.

## Setup and launch

Extract the archive and open a terminal in the `prod` directory.

```powershell
python setup.py
python run.py
```

Open <http://127.0.0.1:8000>. The setup script fetches the locked Cargo dependencies, builds an optimized native binary and runs the tests. The launcher defaults to the original local address, port and motion mode. It rebuilds and restarts the server when source, HTML, bundled fonts or Cargo configuration changes. Development reload clears in memory sessions, as restarting the original FastAPI application did.

To disable development reload:

```powershell
python run.py --no-reload
```

CAPTCHA modes and network settings:

```powershell
python run.py --difficulty motion
python run.py --difficulty balanced
python run.py --difficulty advanced
python run.py --host 127.0.0.1 --port 8080 --no-reload
```

The equivalent commands without Python are:

```sh
cargo build --release --locked
cargo test --release --locked
cargo run --release --locked -- --host 127.0.0.1 --port 8000 --difficulty motion
```

## Structure

```text
prod/
    Cargo.toml
    Cargo.lock
    setup.py
    run.py
    project_tools.py
    README.md
    .gitignore
    src/
        main.rs
        captcha.rs
    pages/
        challenge.html
        content.html
    fonts/
        [six bundled bold fonts and their licenses]
```

* `src/main.rs`: Axum routes, security headers, configuration, session storage, and lifecycle tests.
* `src/captcha.rs`: CAPTCHA rendering, glyph transformations, temporal geometry and validation, indexed APNG encoding, and animation tests.
* `pages/challenge.html`: the original verification template, rendered with server side substitutions.
* `pages/content.html`: byte for byte copy of the supplied portfolio.
* `fonts/`: six redistributable DejaVu and Liberation bold fonts. Assets are compiled into the binary for consistent cross platform behavior. License notices accompany the fonts.
* `Cargo.lock`: checked in dependency resolution. Run Cargo with `--locked` for repeatable CI builds.

## Preserved functionality

| Setting | Value |
| --- | --- |
| Character set | PRVALMNTXY345 |
| Answer length | 6 characters |
| Image dimensions | 320 × 105 pixels |
| Animation frames | 24, infinite loop |
| Default mode | motion, 120 ms per frame |
| Balanced mode | 110 ms per frame |
| Advanced mode | 100 ms per frame |
| Challenge expiry | 10 seconds |
| Verified access expiry | 30 seconds |
| Maximum stored sessions | 1,000 |
| Challenge token | 32 cryptographically random bytes, URL safe Base64 |
| Session cookie | captcha_session, HttpOnly, SameSite=Strict, Path=/ |
| Secure cookie | Set COOKIE_SECURE=1 when HTTPS is available |

The renderer retains the motion mode's stationary glyph stencil, textured background and moving ink, traveling diagonal gap, and indexed four color animation. The balanced and advanced modes retain independently moving glyphs, two textured ribbons, the original coverage limits, glyph local repeated visibility checks, and a shared palette of up to 96 colors. Font rasterization and image interpolation use Rust libraries instead of Pillow, so individual pixels are not expected to match the original renderer.

The answer is generated once using the operating system's cryptographic random generator. Only the flattened animation is sent to the browser. The answer is retained server side. Every valid form submission consumes an unverified challenge even if the answer is wrong, and successful verification rotates the session token. Expired sessions cannot access the protected page. The answer is trimmed and compared without case sensitivity.

## HTTP routes

| Method | Route | Behavior |
| --- | --- | --- |
| GET | / | Generate a new challenge, or redirect verified sessions to content |
| GET | /captcha.png | Return the current challenge as image/png; otherwise 404 |
| POST | /verify | Accept the answer field from the HTML form and redirect |
| GET | /content | Serve the protected portfolio only with a valid verified session |
| POST | /reset | Revoke the session and return to verification |

The browser form uses application/x-www-form-urlencoded. The Rust implementation adds a 4 KiB request body limit and framework level rejection of malformed encoded form bodies.

The original content security policy blocks all scripts, which also blocks the portfolio's existing mobile navigation, filtering and GitHub repository loader. The port allows the trusted inline script by its SHA-256 hash, the existing data URI favicon and requests to api.github.com on the protected content route only. The verification page keeps the original restrictive policy. Other security headers are preserved. No new client side script or external service has been added.

## Configuration

Use the command line arguments above or the following environment variables when launching the compiled binary directly:

| Variable | Default |
| --- | --- |
| HOST | 127.0.0.1 |
| PORT | 8000 |
| CAPTCHA_DIFFICULTY | motion |
| COOKIE_SECURE | 0 |

With the Python launcher, set the address and port via its command line options. The launcher respects CAPTCHA_DIFFICULTY unless overridden with its difficulty argument. COOKIE_SECURE=1 is passed through to the Rust process. Do not enable the secure cookie for plain HTTP served directly on a local development address.

## Preparing for CI/CD and Cloudflare

The supplied project is a native Axum HTTP service. It is not a Cloudflare Workers or Pages deployment bundle and no deployment workflow, credentials, domain changes or Cloudflare configuration are included. Before choosing a CI/CD pipeline, decide whether to run the native binary as an origin service or adapt the request handling and storage to your intended Cloudflare runtime. Keep the CAPTCHA rendering module separate from the HTTP layer for that adaptation.

Suggested local build checks for a future pipeline:

```sh
cargo fmt --check
cargo test --release --locked
cargo build --release --locked
```

Install the rustfmt component if the toolchain does not already include it. Keep Cargo.lock in version control and review dependency updates before publishing.

## Scope and limitations

The folder name describes your proposed production branch of the project, not a production security certification. The port retains the original experimental design and its limitations. No resistance to automated video analysis or accessibility conformance has been established. The 10 second challenge may be difficult for users with visual, motor or cognitive disabilities. In memory sessions are scoped to one running process and disappear when it restarts; they cannot be shared across service instances. Before making the app public, plan a rate limit, accessible verification alternative, abuse and load testing, HTTPS, and a shared session strategy appropriate for the deployment target. Avoid exposing the protected HTML as a public static asset.
