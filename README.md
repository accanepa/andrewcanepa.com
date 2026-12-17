# andrewcanepa.com

[![Rust CI and Cloudflare CD](https://github.com/accanepa/andrewcanepa.com/actions/workflows/rust.yml/badge.svg?branch=main&event=push)](https://github.com/accanepa/andrewcanepa.com/actions/workflows/rust.yml)

[Live portfolio](https://andrewcanepa.com/) · [Rust guide](prod/README.md) · [GitHub Actions](https://github.com/accanepa/andrewcanepa.com/actions) · [LinkedIn](https://www.linkedin.com/in/andrew-canepa/)

I built this portfolio to share my work in software engineering, DevSecOps, and security automation. I prototyped the animated CAPTCHA in **Python with FastAPI**, then ported the application to **Rust with Axum** and deployed it on **Cloudflare Containers**.

I designed the [release workflow](.github/workflows/rust.yml) so the image that passes security checks is the image that goes live. GitHub Actions builds it once, verifies its checksum before publishing, and deploys it by its registry digest.

## Run the portfolio locally

Install [stable Rust and Cargo](https://rustup.rs/), Git, and a native linker for your platform. You can run the Rust application without Python, Docker, or Cloudflare credentials.

```sh
git clone https://github.com/accanepa/andrewcanepa.com.git
cd andrewcanepa.com/prod
cargo run --release --locked
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) to see the verification page. Press `Ctrl+C` to stop the server. The [Rust guide](prod/README.md) covers automatic reload, configuration, and testing.

## How a request reaches the portfolio

```mermaid
flowchart LR
    B["Browser"] --> W["Cloudflare Worker"]
    W -->|HTTP| R["403 Forbidden"]
    W -->|HTTPS| D["Durable Object"]
    D --> C["Cloudflare Container<br/>Rust and Axum"]
```

The [Worker](cloudflare/worker.mjs) rejects public HTTP requests and adds HTTP Strict Transport Security to responses from the application. The Durable Object starts the container when needed and forwards requests to the Rust service.

[Axum](prod/src/main.rs) serves the verification form, checks submissions, and grants temporary access to the [portfolio](prod/pages/content.html). The browser receives the animation and a session cookie. The Rust process holds the expected answer and session state in memory, so restarting the container clears active sessions.

## From commit to production

The [GitHub Actions workflow](.github/workflows/rust.yml) runs on branch pushes, pull requests, a daily schedule, and manual requests. **Only a push to `main` can deploy.** This includes documentation changes. The release job waits for all five checks to pass.

| Check | What it verifies |
| --- | --- |
| Rust | Release tests and compilation pass, formatting is consistent, and Clippy reports no warnings. |
| Dependencies | Cargo Audit checks the locked Rust dependencies against RustSec advisories. |
| Source | Gitleaks scans the checkout and commit history. Actionlint, Bash, and jq check the workflow and deployment files. |
| Deployment tools | Node.js checks the Worker syntax. npm audits Wrangler dependencies and blocks high or critical findings. |
| Container | Grype blocks high or critical findings, including those without a published fix. Runtime tests check the container user, cookies, response headers, and access controls. |

The release job also verifies the audited Wrangler manifest and lockfile before installing the deployment tools. The [deployment script](cloudflare/deploy.sh) publishes the image and Worker using the [custom domain configuration](cloudflare/config.json). Public preview URLs are disabled.

## Explore the code

* Compare the [FastAPI prototype](poc/main.py) with the [Axum implementation](prod/src/main.rs) to see how each handles the same verification flow.
* See how the [Rust renderer](prod/src/captcha.rs) creates an animated PNG using bundled fonts. The [verification page](prod/pages/challenge.html) works without JavaScript.
* Inspect the [Dockerfile](cloudflare/Dockerfile) to see how a static Rust binary and font license notices form the final image. The application runs without root privileges.

## Design limits

The CAPTCHA is an experiment in bot mitigation. The portfolio source is public, and solving the challenge does not verify a visitor’s identity. The current flow requires visitors to read an animation within a time limit. Visitors who cannot see the image need a nonvisual way to continue.

## Author

**Andrew Canepa** · United States Air Force veteran and Cyber Operations student at the University of Arizona

[GitHub](https://github.com/accanepa) · [Website support](mailto:administrator@andrewcanepa.com)
