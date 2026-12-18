//! HTTP safeguards and cached, script free pages shared with the Python prototype.
use crate::captcha::{CHALLENGE_TTL, LENGTH};
use axum::{
    body::Bytes,
    extract::{Request, State},
    http::{header, HeaderMap, HeaderValue, Method, StatusCode},
    middleware::Next,
    response::{Html, IntoResponse, Response},
};
use base64::{engine::general_purpose::STANDARD, Engine};
use flate2::{write::GzEncoder, Compression};
use sha2::{Digest, Sha256};
use std::{env, io::Write, net::IpAddr, sync::LazyLock};

const POLICY: &str = "default-src 'none'; script-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; img-src 'self'";
const PUBLIC_HOST: &str = "andrewcanepa.com";
pub const MAX_FORM_BYTES: usize = 4096;

pub fn render_challenge(error: bool) -> String {
    let message = if error {
        "<p class=\"error\" role=\"alert\">Incorrect or expired code. Try the new image.</p>"
    } else {
        ""
    };
    include_str!("../pages/challenge.html")
        .replace("$code_length", &LENGTH.to_string())
        .replace("$ttl_seconds", &CHALLENGE_TTL.to_string())
        .replace("$status_message", message)
}

pub struct Page {
    raw: Bytes,
    compressed: Bytes,
    policy: HeaderValue,
}

impl Page {
    fn new(html: &str) -> Self {
        // HTML parsing normalizes line endings before computing the style hash.
        let text = html.replace("\r\n", "\n").replace('\r', "\n");
        let (css, _) = text
            .split_once("<style>")
            .and_then(|(_, s)| s.split_once("</style>"))
            .expect("each embedded page needs a style block");
        let hash = STANDARD.encode(Sha256::digest(css.as_bytes()));
        let policy = format!("{POLICY}; style-src 'sha256-{hash}'; style-src-attr 'none'");
        let mut encoder = GzEncoder::new(Vec::new(), Compression::new(5));
        encoder.write_all(text.as_bytes()).unwrap();
        Self {
            raw: text.into(),
            compressed: encoder.finish().unwrap().into(),
            policy: HeaderValue::from_str(&policy).unwrap(),
        }
    }

    pub fn response(&self, headers: &HeaderMap) -> Response {
        let gzip = headers
            .get_all(header::ACCEPT_ENCODING)
            .iter()
            .filter_map(|h| h.to_str().ok())
            .flat_map(|h| h.split(','))
            .any(accepts_gzip);
        let body = if gzip { &self.compressed } else { &self.raw };
        let mut response = Html(body.clone()).into_response();
        let h = response.headers_mut();
        if gzip {
            h.insert(header::CONTENT_ENCODING, HeaderValue::from_static("gzip"));
        }
        h.insert(header::VARY, HeaderValue::from_static("Accept-Encoding"));
        h.insert(header::CONTENT_SECURITY_POLICY, self.policy.clone());
        response
    }
}

fn accepts_gzip(entry: &str) -> bool {
    let (name, params) = entry.split_once(';').unwrap_or((entry, ""));
    name.trim().eq_ignore_ascii_case("gzip")
        && (params.is_empty()
            || params.split_once('=').is_some_and(|(key, value)| {
                key.trim().eq_ignore_ascii_case("q")
                    && value
                        .trim()
                        .parse::<f32>()
                        .is_ok_and(|q| q > 0.0 && q <= 1.0)
            }))
}

pub static CHALLENGE: LazyLock<Page> = LazyLock::new(|| Page::new(&render_challenge(false)));
pub static RETRY: LazyLock<Page> = LazyLock::new(|| Page::new(&render_challenge(true)));
pub static CONTENT: LazyLock<Page> =
    LazyLock::new(|| Page::new(include_str!("../pages/content.html")));

pub async fn favicon() -> impl IntoResponse {
    (
        [(header::CONTENT_TYPE, "image/svg+xml")],
        include_str!("../pages/favicon.svg"),
    )
}

pub fn read_answer(headers: &HeaderMap, body: &[u8]) -> Result<String, StatusCode> {
    // The Bytes extractor enforces the same limit for fixed and streamed bodies.
    if body.is_empty() {
        return Ok(String::new());
    }
    let media = headers
        .get(header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.split(';').next())
        .unwrap_or_default()
        .trim();
    if !media.eq_ignore_ascii_case("application/x-www-form-urlencoded") {
        return Err(StatusCode::UNSUPPORTED_MEDIA_TYPE);
    }
    if !body.is_ascii() || body.contains(&b'&') {
        return Err(StatusCode::BAD_REQUEST);
    }
    let Some((key, value)) = form_urlencoded::parse(body).next() else {
        return Ok(String::new());
    };
    if key.contains('\u{fffd}') || value.contains('\u{fffd}') {
        return Err(StatusCode::BAD_REQUEST);
    }
    Ok(if key == "answer" {
        value.trim().to_owned()
    } else {
        String::new()
    })
}

pub struct Site {
    pub secure: bool,
    hosts: Vec<String>,
}

impl Site {
    pub fn new(secure: bool) -> Self {
        let hosts = env::var("PROD_ALLOWED_HOSTS")
            .unwrap_or_default()
            .split(',')
            .map(|name| name.trim().to_ascii_lowercase())
            .filter(|name| !name.is_empty())
            .collect();
        Self { secure, hosts }
    }

    fn check(&self, request: &Request) -> Result<(), (StatusCode, &'static str)> {
        let headers = request.headers();
        let invalid = (StatusCode::BAD_REQUEST, "Invalid host.");
        let mut values = headers.get_all(header::HOST).iter();
        let host = values
            .next()
            .and_then(|h| h.to_str().ok())
            .ok_or(invalid)?
            .to_ascii_lowercase();
        if values.next().is_some() {
            return Err(invalid);
        }
        let (name, port) = if host == "[::1]" {
            (host.as_str(), None)
        } else if let Some((name, port)) = host.rsplit_once(':') {
            (name, Some(port))
        } else {
            (host.as_str(), None)
        };
        if let Some(p) = port {
            if p.len() > 5
                || !p.bytes().all(|c| c.is_ascii_digit())
                || p.parse::<u16>().unwrap_or(0) == 0
            {
                return Err((StatusCode::BAD_REQUEST, "Invalid port."));
            }
        }
        // The private Worker binding rewrites Host, including for its readiness probe.
        let container = self.secure && name == "container";
        let local = matches!(name, "localhost" | "127.0.0.1" | "[::1]");
        let configured = name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'-'))
            && self.hosts.iter().any(|h| h == name);
        if !(local || container || name == PUBLIC_HOST || configured) {
            return Err(invalid);
        }
        if request.method() != Method::POST {
            return Ok(());
        }
        if let Some(size) = headers.get(header::CONTENT_LENGTH) {
            let size = size.as_bytes();
            if size.is_empty() || !size.iter().all(u8::is_ascii_digit) {
                return Err((StatusCode::BAD_REQUEST, "Invalid length."));
            }
            if size.len() > 10
                || std::str::from_utf8(size)
                    .ok()
                    .and_then(|s| s.parse::<usize>().ok())
                    .is_none_or(|n| n > MAX_FORM_BYTES)
            {
                return Err((StatusCode::PAYLOAD_TOO_LARGE, "Form too large."));
            }
        }
        let target = if container {
            format!("https://{PUBLIC_HOST}")
        } else {
            let scheme = if self.secure { "https" } else { "http" };
            format!("{scheme}://{host}")
        };
        let site = headers.get("sec-fetch-site");
        let same_origin = site.is_some_and(|v| v == "same-origin");
        let mut origins = headers.get_all(header::ORIGIN).iter();
        let valid_origin = origins.next().is_none_or(|v| {
            v.as_bytes().eq_ignore_ascii_case(target.as_bytes()) || (v == "null" && same_origin)
        });
        if (site.is_some() && !same_origin)
            || headers.get_all("sec-fetch-site").iter().count() > 1
            || !valid_origin
            || origins.next().is_some()
        {
            return Err((
                StatusCode::FORBIDDEN,
                "This form must be submitted from this site.",
            ));
        }
        Ok(())
    }

    pub fn peer(&self, headers: &HeaderMap, socket_ip: IpAddr) -> IpAddr {
        // Only the private Cloudflare binding supplies the visitor address.
        // Direct connections use the socket peer, ignoring forwarded addresses.
        if self.secure
            && headers
                .get(header::HOST)
                .is_some_and(|v| v == "container" || v == "container:8080")
            && headers
                .get("x-forwarded-proto")
                .is_some_and(|v| v == "https")
        {
            if let Some(ip) = headers
                .get("cf-connecting-ip")
                .and_then(|v| v.to_str().ok())
                .and_then(|s| s.parse().ok())
            {
                return ip;
            }
        }
        socket_ip
    }
}

pub async fn security_headers(
    State(state): State<crate::Shared>,
    request: Request,
    next: Next,
) -> Response {
    let post = request.method() == Method::POST;
    let mut response = match state.site.check(&request) {
        Ok(()) => next.run(request).await,
        Err(error) => error.into_response(),
    };
    let h = response.headers_mut();
    h.insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    h.insert(
        header::X_CONTENT_TYPE_OPTIONS,
        HeaderValue::from_static("nosniff"),
    );
    h.insert(
        header::REFERRER_POLICY,
        HeaderValue::from_static("no-referrer"),
    );
    h.insert(header::X_FRAME_OPTIONS, HeaderValue::from_static("DENY"));
    h.insert(
        "cross-origin-opener-policy",
        HeaderValue::from_static("same-origin"),
    );
    h.insert(
        "cross-origin-resource-policy",
        HeaderValue::from_static("same-origin"),
    );
    h.insert(
        "cross-origin-embedder-policy",
        HeaderValue::from_static("require-corp"),
    );
    h.insert(
        "permissions-policy",
        HeaderValue::from_static(
            "camera=(), microphone=(), geolocation=(), payment=(), usb=(), display-capture=()",
        ),
    );
    h.entry(header::CONTENT_SECURITY_POLICY)
        .or_insert(HeaderValue::from_static(POLICY));
    if state.site.secure {
        h.insert(
            header::STRICT_TRANSPORT_SECURITY,
            HeaderValue::from_static("max-age=86400"),
        );
    }
    if post {
        h.append(
            header::VARY,
            HeaderValue::from_static("Origin, Sec-Fetch-Site"),
        );
    }
    response
}
