//! Axum web application preserving the PoC's server-side verification flow.
mod captcha;

use axum::{
    body::Body,
    extract::{rejection::FormRejection, DefaultBodyLimit, Form, Query, Request, State},
    http::{header, HeaderMap, HeaderValue, StatusCode},
    middleware::{self, Next},
    response::{Html, IntoResponse, Response},
    routing::{get, post},
    Router,
};
use base64::{
    engine::general_purpose::{STANDARD, URL_SAFE_NO_PAD},
    Engine,
};
use captcha::{create_captcha, Difficulty, LENGTH};
use rand::{rngs::OsRng, RngCore};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    env,
    sync::{Arc, Mutex, OnceLock},
    time::{Duration, Instant},
};
use subtle::ConstantTimeEq;

const COOKIE: &str = "captcha_session";
const CHALLENGE_TTL: u64 = 10;
const ACCESS_TTL: u64 = 30;
const MAX_SESSIONS: usize = 1000;
const HTML: &str = include_str!("../pages/content.html");
const CHALLENGE: &str = include_str!("../pages/challenge.html");
const POLICY: &str = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'";

#[derive(Clone)]
struct Session {
    expires_at: Instant,
    answer: Option<String>,
    image: Option<Arc<[u8]>>,
    verified: bool,
}
impl Session {
    fn challenge(answer: String, image: Vec<u8>) -> Self {
        Self {
            expires_at: Instant::now() + Duration::from_secs(CHALLENGE_TTL),
            answer: Some(answer),
            image: Some(image.into()),
            verified: false,
        }
    }
    fn access() -> Self {
        Self {
            expires_at: Instant::now() + Duration::from_secs(ACCESS_TTL),
            answer: None,
            image: None,
            verified: true,
        }
    }
}

struct AppState {
    sessions: Mutex<HashMap<String, Session>>,
    secure_cookie: bool,
    difficulty: Difficulty,
}
impl AppState {
    fn new(secure_cookie: bool, difficulty: Difficulty) -> Self {
        Self {
            sessions: Mutex::new(HashMap::new()),
            secure_cookie,
            difficulty,
        }
    }
}
type Shared = Arc<AppState>;
fn remove_expired(sessions: &mut HashMap<String, Session>) {
    let now = Instant::now();
    sessions.retain(|_, s| s.expires_at > now);
}
fn new_token() -> String {
    let mut bytes = [0; 32];
    OsRng.fill_bytes(&mut bytes);
    URL_SAFE_NO_PAD.encode(bytes)
}
fn token(headers: &HeaderMap) -> String {
    for value in headers.get_all(header::COOKIE) {
        if let Ok(s) = value.to_str() {
            for item in s.split(';') {
                if let Some((name, value)) = item.trim().split_once('=') {
                    if name == COOKIE {
                        return value.to_owned();
                    }
                }
            }
        }
    }
    String::new()
}
fn session_cookie(response: &mut Response, token: &str, ttl: u64, secure: bool) {
    let suffix = if secure { "; Secure" } else { "" };
    let expires = if ttl == 0 {
        "; Expires=Thu, 01 Jan 1970 00:00:00 GMT"
    } else {
        ""
    };
    let cookie = format!(
        "{COOKIE}={token}; Max-Age={ttl}; Path=/; HttpOnly; SameSite=Strict{suffix}{expires}"
    );
    // Only server-generated base64url tokens and fixed attributes reach the header.
    response
        .headers_mut()
        .insert(header::SET_COOKIE, HeaderValue::from_str(&cookie).unwrap());
}
fn redirect(path: &'static str) -> Response {
    (StatusCode::SEE_OTHER, [(header::LOCATION, path)]).into_response()
}
// Use the same placeholders as the corrected Python project's challenge.html.
// Only known, server-controlled values are inserted; no visitor input is interpolated.
fn render_challenge(error: bool) -> String {
    let status_message = if error {
        "<p class=\"error\" role=\"alert\">Incorrect or expired code. Try the new image.</p>"
    } else {
        ""
    };
    CHALLENGE
        .replace("$code_length", &LENGTH.to_string())
        .replace("$ttl_seconds", &CHALLENGE_TTL.to_string())
        .replace("$status_message", status_message)
}

// Hash only the trusted inline script already present in the supplied portfolio.
// HTML parsing normalizes CRLF and CR to LF before CSP computes the script hash.
fn portfolio_policy() -> &'static HeaderValue {
    static VALUE: OnceLock<HeaderValue> = OnceLock::new();
    VALUE.get_or_init(|| {
        let normalized=HTML.replace("\r\n","\n").replace('\r',"\n");
        let script=normalized.split_once("<script>").and_then(|(_,s)|s.split_once("</script>"))
            .map(|(s,_)|s).expect("portfolio's inline script must exist");
        let hash=STANDARD.encode(Sha256::digest(script.as_bytes()));
        let policy=format!("default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; script-src 'sha256-{hash}'; connect-src https://api.github.com; form-action 'self'; frame-ancestors 'none'; base-uri 'none'");
        HeaderValue::from_str(&policy).unwrap()
    })
}
async fn security_headers(request: Request, next: Next) -> Response {
    let mut r = next.run(request).await;
    let h = r.headers_mut();
    h.insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    h.insert(
        header::X_CONTENT_TYPE_OPTIONS,
        HeaderValue::from_static("nosniff"),
    );
    h.insert(
        header::REFERRER_POLICY,
        HeaderValue::from_static("no-referrer"),
    );
    if !h.contains_key(header::CONTENT_SECURITY_POLICY) {
        h.insert(
            header::CONTENT_SECURITY_POLICY,
            HeaderValue::from_static(POLICY),
        );
    }
    r
}

#[derive(Deserialize, Default)]
struct IndexQuery {
    #[serde(default)]
    error: String,
}

async fn index(
    State(state): State<Shared>,
    headers: HeaderMap,
    Query(query): Query<IndexQuery>,
) -> Response {
    let old_token = token(&headers);
    // Rendering is CPU-bound; avoid blocking Axum's async executor. Maintain
    // the original process-wide lock to keep session capacity accounting atomic.
    match tokio::task::spawn_blocking(move || {
        let mut sessions = state.sessions.lock().unwrap();
        remove_expired(&mut sessions);
        if sessions.get(&old_token).is_some_and(|s| s.verified) {
            return redirect("/content");
        }
        sessions.remove(&old_token);
        if sessions.len() >= MAX_SESSIONS {
            return (
                StatusCode::SERVICE_UNAVAILABLE,
                Html("Server busy. Please try again shortly."),
            )
                .into_response();
        }
        let (answer, image) = match create_captcha(state.difficulty) {
            Ok(value) => value,
            Err(e) => {
                eprintln!("CAPTCHA generation failed: {e}");
                return (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    "Unable to generate CAPTCHA. Please try again.",
                )
                    .into_response();
            }
        };
        let id = new_token();
        sessions.insert(id.clone(), Session::challenge(answer, image));
        let mut response = Html(render_challenge(query.error == "captcha")).into_response();
        session_cookie(&mut response, &id, CHALLENGE_TTL, state.secure_cookie);
        response
    })
    .await
    {
        Ok(response) => response,
        Err(e) => {
            eprintln!("CAPTCHA worker failed: {e}");
            StatusCode::INTERNAL_SERVER_ERROR.into_response()
        }
    }
}

async fn captcha_image(State(state): State<Shared>, headers: HeaderMap) -> Response {
    let mut sessions = state.sessions.lock().unwrap();
    remove_expired(&mut sessions);
    if let Some(s) = sessions.get(&token(&headers)) {
        if !s.verified {
            if let Some(bytes) = &s.image {
                return (
                    [(header::CONTENT_TYPE, "image/png")],
                    Body::from(bytes.to_vec()),
                )
                    .into_response();
            }
        }
    }
    StatusCode::NOT_FOUND.into_response()
}

#[derive(Deserialize, Default)]
struct VerifyForm {
    #[serde(default)]
    answer: String,
}

async fn verify(
    State(state): State<Shared>,
    headers: HeaderMap,
    form: Result<Form<VerifyForm>, FormRejection>,
) -> Response {
    let id = token(&headers);
    let mut sessions = state.sessions.lock().unwrap();
    remove_expired(&mut sessions);
    if sessions.get(&id).is_some_and(|s| s.verified) {
        return redirect("/content");
    }
    // Like the original optional field, an absent form is an empty answer.
    // Malformed or oversized encoded forms retain the framework's rejection.
    let form = match form {
        Ok(Form(form)) => form,
        Err(FormRejection::InvalidFormContentType(_)) => VerifyForm::default(),
        Err(err) => return err.into_response(),
    };
    // A submission consumes the current challenge regardless of the result.
    let answer = form.answer.trim().to_uppercase();
    let correct = sessions
        .remove(&id)
        .and_then(|s| s.answer)
        .is_some_and(|expected| bool::from(expected.as_bytes().ct_eq(answer.as_bytes())));
    if correct {
        let verified_token = new_token();
        sessions.insert(verified_token.clone(), Session::access());
        let mut r = redirect("/content");
        session_cookie(&mut r, &verified_token, ACCESS_TTL, state.secure_cookie);
        r
    } else {
        let mut r = redirect("/?error=captcha");
        session_cookie(&mut r, "", 0, state.secure_cookie);
        r
    }
}
async fn content(State(state): State<Shared>, headers: HeaderMap) -> Response {
    let mut sessions = state.sessions.lock().unwrap();
    remove_expired(&mut sessions);
    if !sessions.get(&token(&headers)).is_some_and(|s| s.verified) {
        return redirect("/");
    }
    let mut r = Html(HTML).into_response();
    r.headers_mut()
        .insert(header::CONTENT_SECURITY_POLICY, portfolio_policy().clone());
    r
}
async fn reset(State(state): State<Shared>, headers: HeaderMap) -> Response {
    state.sessions.lock().unwrap().remove(&token(&headers));
    let mut r = redirect("/");
    session_cookie(&mut r, "", 0, state.secure_cookie);
    r
}

fn app(state: Shared) -> Router {
    Router::new()
        .route("/", get(index))
        .route("/captcha.png", get(captcha_image))
        .route("/verify", post(verify))
        .route("/content", get(content))
        .route("/reset", post(reset))
        .layer(DefaultBodyLimit::max(4096))
        .layer(middleware::from_fn(security_headers))
        .with_state(state)
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let mut host = env::var("HOST").unwrap_or_else(|_| "127.0.0.1".into());
    let mut port = env::var("PORT")
        .unwrap_or_else(|_| "8000".into())
        .parse::<u16>()?;
    let mut difficulty = env::var("CAPTCHA_DIFFICULTY").unwrap_or_else(|_| "motion".into());
    let mut args = env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--host" => host = args.next().ok_or("Missing host")?,
            "--port" => port = args.next().ok_or("Missing port")?.parse()?,
            "--difficulty" => difficulty = args.next().ok_or("Missing difficulty")?,
            "--help" | "-h" => {
                println!("Usage: prod [--host ADDRESS] [--port PORT] [--difficulty motion|balanced|advanced]");
                return Ok(());
            }
            _ => return Err(format!("Unknown argument: {arg}").into()),
        }
    }
    if port == 0 {
        return Err("Port must be between 1 and 65535".into());
    }
    let mode = Difficulty::parse(&difficulty)?;
    let secure = env::var("COOKIE_SECURE").as_deref() == Ok("1");
    let state = Arc::new(AppState::new(secure, mode));
    let listener = tokio::net::TcpListener::bind((host.as_str(), port)).await?;
    println!(
        "CAPTCHA server listening on http://{} (mode: {difficulty})",
        listener.local_addr()?
    );
    if secure {
        println!("Secure cookies enabled; use an HTTPS reverse proxy.");
    }
    axum::serve(listener, app(state))
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
        })
        .await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::body::to_bytes;
    use tower::ServiceExt;

    async fn request(router: &Router, method: &str, path: &str, id: &str, body: &str) -> Response {
        let req = axum::http::Request::builder()
            .method(method)
            .uri(path)
            .header(header::COOKIE, format!("{COOKIE}={id}"))
            .header(header::CONTENT_TYPE, "application/x-www-form-urlencoded")
            .body(Body::from(body.to_owned()))
            .unwrap();
        router.clone().oneshot(req).await.unwrap()
    }
    fn response_token(r: &Response) -> String {
        r.headers()[header::SET_COOKIE]
            .to_str()
            .unwrap()
            .split(';')
            .next()
            .unwrap()
            .split_once('=')
            .unwrap()
            .1
            .to_owned()
    }

    #[test]
    fn shared_challenge_template() {
        assert!(CHALLENGE.contains("$code_length"));
        assert!(CHALLENGE.contains("$ttl_seconds"));
        assert!(CHALLENGE.contains("$status_message"));
        for error in [false, true] {
            let html = render_challenge(error);
            assert!(html.contains("Enter the 6 characters"));
            assert!(html.contains("minlength=\"6\" maxlength=\"6\""));
            assert!(html.contains("The code expires after 10 seconds."));
            assert!(html.contains("action=\"/verify\" method=\"post\""));
            assert!(html.contains("src=\"/captcha.png\""));
            assert_eq!(html.contains("Incorrect or expired code."), error);
            assert!(!html.contains("$code_length"));
            assert!(!html.contains("$ttl_seconds"));
            assert!(!html.contains("$status_message"));
        }
    }

    #[tokio::test]
    async fn verification_lifecycle() {
        let state = Arc::new(AppState::new(false, Difficulty::Motion));
        let router = app(state.clone());
        for path in ["/pages/content.html", "/pages/challenge.html"] {
            assert_eq!(request(&router, "GET", path, "", "").await.status(), 404);
        }
        let no_content = request(&router, "GET", "/content", "", "").await;
        assert_eq!(no_content.status(), 303);
        assert_eq!(no_content.headers()[header::LOCATION], "/");
        let challenge = request(&router, "GET", "/", "", "").await;
        assert_eq!(challenge.status(), 200);
        let cookie = challenge.headers()[header::SET_COOKIE].to_str().unwrap();
        assert!(
            cookie.contains("Max-Age=10")
                && cookie.contains("HttpOnly")
                && cookie.contains("SameSite=Strict")
        );
        assert!(!cookie.contains("Secure"));
        assert_eq!(challenge.headers()[header::CACHE_CONTROL], "no-store");
        let id = response_token(&challenge);
        let real = state
            .sessions
            .lock()
            .unwrap()
            .get(&id)
            .unwrap()
            .answer
            .clone()
            .unwrap();
        let html = to_bytes(challenge.into_body(), 100_000).await.unwrap();
        assert!(String::from_utf8_lossy(&html).contains("Enter the 6 characters"));
        assert!(!String::from_utf8_lossy(&html).contains(&real));
        let png = request(&router, "GET", "/captcha.png", &id, "").await;
        assert_eq!(png.status(), 200);
        assert_eq!(png.headers()[header::CONTENT_TYPE], "image/png");
        assert!(to_bytes(png.into_body(), 2_000_000)
            .await
            .unwrap()
            .starts_with(b"\x89PNG\r\n\x1a\n"));
        let verified = request(
            &router,
            "POST",
            "/verify",
            &id,
            &format!("answer=+{}+", real.to_lowercase()),
        )
        .await;
        assert_eq!(verified.status(), 303);
        assert_eq!(verified.headers()[header::LOCATION], "/content");
        let access = response_token(&verified);
        assert_ne!(id, access);
        assert!(verified.headers()[header::SET_COOKIE]
            .to_str()
            .unwrap()
            .contains("Max-Age=30"));
        assert_eq!(
            request(&router, "GET", "/captcha.png", &id, "")
                .await
                .status(),
            404
        );
        assert_eq!(
            request(&router, "GET", "/content", &id, "").await.status(),
            303
        );
        assert_eq!(
            request(&router, "GET", "/", &access, "").await.headers()[header::LOCATION],
            "/content"
        );
        assert_eq!(
            request(&router, "POST", "/verify", &access, "answer=invalid")
                .await
                .headers()[header::LOCATION],
            "/content"
        );
        let content = request(&router, "GET", "/content", &access, "").await;
        assert_eq!(content.status(), 200);
        assert!(content.headers()[header::CONTENT_SECURITY_POLICY]
            .to_str()
            .unwrap()
            .contains("script-src 'sha256-"));
        assert_eq!(
            &to_bytes(content.into_body(), 100_000).await.unwrap()[..],
            HTML.as_bytes()
        );
        let reset = request(&router, "POST", "/reset", &access, "").await;
        assert_eq!(reset.status(), 303);
        assert!(reset.headers()[header::SET_COOKIE]
            .to_str()
            .unwrap()
            .contains("Max-Age=0"));
        assert_eq!(
            request(&router, "GET", "/content", &access, "")
                .await
                .status(),
            303
        );
    }

    #[tokio::test]
    async fn failure_consumes_challenge_and_expired_access_is_rejected() {
        let state = Arc::new(AppState::new(true, Difficulty::Motion));
        let router = app(state.clone());
        {
            let mut sessions = state.sessions.lock().unwrap();
            sessions.insert("test".into(), Session::challenge("PRVAL3".into(), vec![0]));
            let mut expired = Session::access();
            expired.expires_at = Instant::now() - Duration::from_secs(1);
            sessions.insert("expired".into(), expired);
            let mut expired_challenge = Session::challenge("PRVAL3".into(), vec![0]);
            expired_challenge.expires_at = Instant::now() - Duration::from_secs(1);
            sessions.insert("old".into(), expired_challenge);
        }
        let fail = request(&router, "POST", "/verify", "test", "answer=wrong").await;
        assert_eq!(fail.headers()[header::LOCATION], "/?error=captcha");
        let cookie = fail.headers()[header::SET_COOKIE].to_str().unwrap();
        assert!(cookie.contains("Max-Age=0") && cookie.contains("Secure"));
        assert_eq!(
            request(&router, "POST", "/verify", "test", "answer=PRVAL3")
                .await
                .headers()[header::LOCATION],
            "/?error=captcha"
        );
        assert_eq!(
            request(&router, "GET", "/content", "expired", "")
                .await
                .status(),
            303
        );
        assert_eq!(
            request(&router, "GET", "/captcha.png", "old", "")
                .await
                .status(),
            404
        );
        let fresh = request(&router, "GET", "/?error=captcha", "", "").await;
        assert_eq!(fresh.status(), 200);
        assert!(fresh.headers()[header::SET_COOKIE]
            .to_str()
            .unwrap()
            .contains("Secure"));
        assert!(
            String::from_utf8_lossy(&to_bytes(fresh.into_body(), 20_000).await.unwrap())
                .contains("Incorrect or expired code.")
        );
    }

    #[tokio::test]
    async fn session_cap_and_refresh() {
        let state = Arc::new(AppState::new(false, Difficulty::Motion));
        let router = app(state.clone());
        {
            let mut sessions = state.sessions.lock().unwrap();
            for i in 0..MAX_SESSIONS {
                sessions.insert(i.to_string(), Session::challenge("PRVAL3".into(), vec![0]));
            }
        }
        assert_eq!(
            request(&router, "GET", "/", "unknown", "").await.status(),
            503
        );
        let refresh = request(&router, "GET", "/", "0", "").await;
        assert_eq!(refresh.status(), 200);
        assert!(!state.sessions.lock().unwrap().contains_key("0"));
        assert_eq!(state.sessions.lock().unwrap().len(), MAX_SESSIONS);
    }
}
