//! Axum web application preserving the PoC's server-side verification flow.
mod captcha;
mod web;

use axum::{
    body::Bytes,
    extract::{ConnectInfo, DefaultBodyLimit, Query, Request, State},
    http::{header, HeaderMap, HeaderValue, StatusCode},
    middleware,
    response::{IntoResponse, Response},
    routing::{get, post},
    Router,
};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use captcha::{create_captcha, Difficulty, CHALLENGE_TTL, LENGTH};
use rand::{rngs::OsRng, RngCore};
use serde::Deserialize;
use std::{
    collections::{HashMap, VecDeque},
    env,
    net::{IpAddr, SocketAddr},
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use subtle::ConstantTimeEq;

const COOKIE: &str = "captcha_session";
const ACCESS_TTL: u64 = 30;
const MAX_SESSIONS: usize = 1000;
const MAX_RENDERERS: usize = 2;
const CHALLENGES_PER_MINUTE: usize = 30;
const WINDOW: Duration = Duration::from_secs(60);

struct Session {
    expires_at: Instant,
    answer: Option<String>,
    image: Option<Bytes>,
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

#[derive(Default)]
struct Store {
    sessions: HashMap<String, Session>,
    rendering: usize,
    recent: HashMap<IpAddr, VecDeque<Instant>>,
    last_cleanup: Option<Instant>,
}

impl Store {
    fn current(&mut self, id: &str) -> Option<&Session> {
        if self.sessions.get(id)?.expires_at <= Instant::now() {
            self.sessions.remove(id);
            return None;
        }
        self.sessions.get(id)
    }

    fn reserve(&mut self, peer: IpAddr, old: &str) -> Result<(), Rejection> {
        if self.current(old).is_some_and(|s| s.verified) {
            return Err(Rejection::Verified);
        }
        let now = Instant::now();
        if self
            .last_cleanup
            .is_none_or(|last| now.duration_since(last) >= Duration::from_secs(1))
        {
            self.sessions.retain(|_, session| session.expires_at > now);
            self.recent.retain(|_, times| {
                times
                    .back()
                    .is_some_and(|&t| now.duration_since(t) < WINDOW)
            });
            self.last_cleanup = Some(now);
        }
        // A refresh can replace its own slot even when the session table is full.
        if self.rendering >= MAX_RENDERERS
            || (self.sessions.len() + self.rendering >= MAX_SESSIONS
                && !self.sessions.contains_key(old))
            || (self.recent.len() >= MAX_SESSIONS && !self.recent.contains_key(&peer))
        {
            return Err(Rejection::Busy);
        }
        let times = self.recent.entry(peer).or_default();
        while times
            .front()
            .is_some_and(|&t| now.duration_since(t) >= WINDOW)
        {
            times.pop_front();
        }
        if times.len() >= CHALLENGES_PER_MINUTE {
            return Err(Rejection::Limited(
                WINDOW.as_secs() - now.duration_since(times[0]).as_secs(),
            ));
        }
        times.push_back(now);
        self.sessions.remove(old);
        self.rendering += 1;
        Ok(())
    }
}

#[derive(Debug, PartialEq)]
enum Rejection {
    Verified,
    Busy,
    Limited(u64),
}

impl IntoResponse for Rejection {
    fn into_response(self) -> Response {
        match self {
            Self::Verified => redirect("/content"),
            Self::Busy => (
                StatusCode::SERVICE_UNAVAILABLE,
                [(header::RETRY_AFTER, "1")],
                "Server busy. Try again shortly.",
            )
                .into_response(),
            Self::Limited(wait) => (
                StatusCode::TOO_MANY_REQUESTS,
                [(header::RETRY_AFTER, wait.to_string())],
                format!("Please retry in {wait} seconds."),
            )
                .into_response(),
        }
    }
}

struct AppState {
    store: Mutex<Store>,
    site: web::Site,
    difficulty: Difficulty,
}
impl AppState {
    fn new(secure_cookie: bool, difficulty: Difficulty) -> Self {
        Self {
            store: Mutex::new(Store::default()),
            site: web::Site::new(secure_cookie),
            difficulty,
        }
    }
}
type Shared = Arc<AppState>;

// The blocking worker owns its reservation even if the client disconnects.
// Unwinding or failing to render also returns the slot.
struct RenderSlot {
    state: Shared,
    pending: bool,
}

impl RenderSlot {
    fn reserve(state: Shared, peer: IpAddr, old: &str) -> Result<Self, Rejection> {
        state.store.lock().unwrap().reserve(peer, old)?;
        Ok(Self {
            state,
            pending: true,
        })
    }

    fn render(mut self) -> Result<String, Box<dyn std::error::Error + Send + Sync>> {
        let (answer, image) = create_captcha(self.state.difficulty)?;
        let id = new_token();
        // Convert the reservation to a live session in one critical section.
        let mut store = self.state.store.lock().unwrap();
        store
            .sessions
            .insert(id.clone(), Session::challenge(answer, image));
        store.rendering -= 1;
        self.pending = false;
        Ok(id)
    }
}

impl Drop for RenderSlot {
    fn drop(&mut self) {
        if self.pending {
            self.state.store.lock().unwrap().rendering -= 1;
        }
    }
}

fn new_token() -> String {
    let mut bytes = [0; 32];
    OsRng.fill_bytes(&mut bytes);
    URL_SAFE_NO_PAD.encode(bytes)
}
fn token(headers: &HeaderMap) -> &str {
    for value in headers.get_all(header::COOKIE) {
        if let Ok(s) = value.to_str() {
            for item in s.split(';') {
                if let Some((name, value)) = item.trim().split_once('=') {
                    if name == COOKIE {
                        return value;
                    }
                }
            }
        }
    }
    ""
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
#[derive(Deserialize, Default)]
struct IndexQuery {
    #[serde(default)]
    error: String,
}

async fn index(
    State(state): State<Shared>,
    ConnectInfo(addr): ConnectInfo<SocketAddr>,
    Query(query): Query<IndexQuery>,
    request: Request,
) -> Response {
    let headers = request.headers();
    let peer = state.site.peer(headers, addr.ip());
    let slot = match RenderSlot::reserve(state.clone(), peer, token(headers)) {
        Ok(slot) => slot,
        Err(error) => return error.into_response(),
    };
    let result = tokio::task::spawn_blocking(move || slot.render()).await;
    let id = match result {
        Ok(Ok(id)) => id,
        Ok(Err(e)) => {
            eprintln!("CAPTCHA generation failed: {e}");
            return (
                StatusCode::SERVICE_UNAVAILABLE,
                "Unable to generate a code. Try again shortly.",
            )
                .into_response();
        }
        Err(e) => {
            eprintln!("CAPTCHA worker failed: {e}");
            return (StatusCode::INTERNAL_SERVER_ERROR, "Service unavailable.").into_response();
        }
    };
    let page = if query.error == "captcha" {
        &web::RETRY
    } else {
        &web::CHALLENGE
    };
    let mut response = page.response(headers);
    session_cookie(&mut response, &id, CHALLENGE_TTL, state.site.secure);
    response
}

async fn captcha_image(State(state): State<Shared>, request: Request) -> Response {
    let id = token(request.headers());
    let image = state
        .store
        .lock()
        .unwrap()
        .current(id)
        .and_then(|s| s.image.clone());
    match image {
        Some(bytes) => ([(header::CONTENT_TYPE, "image/png")], bytes).into_response(),
        None => StatusCode::NOT_FOUND.into_response(),
    }
}

async fn verify(State(state): State<Shared>, headers: HeaderMap, body: Bytes) -> Response {
    let mut answer = match web::read_answer(&headers, &body) {
        Ok(answer) => answer,
        Err(status) => return status.into_response(),
    };
    answer.make_ascii_uppercase();
    let id = token(&headers);
    let mut store = state.store.lock().unwrap();
    if store.current(id).is_some_and(|s| s.verified) {
        return redirect("/content");
    }
    // Consume each challenge once. ASCII case conversion never expands the input.
    let correct = store
        .sessions
        .remove(id)
        .and_then(|s| s.answer)
        .is_some_and(|expected| {
            answer.len() == LENGTH
                && answer.is_ascii()
                && bool::from(expected.as_bytes().ct_eq(answer.as_bytes()))
        });
    if correct {
        let verified_token = new_token();
        store
            .sessions
            .insert(verified_token.clone(), Session::access());
        drop(store);
        let mut r = redirect("/content");
        session_cookie(&mut r, &verified_token, ACCESS_TTL, state.site.secure);
        r
    } else {
        drop(store);
        let mut r = redirect("/?error=captcha");
        session_cookie(&mut r, "", 0, state.site.secure);
        r
    }
}

async fn content(State(state): State<Shared>, request: Request) -> Response {
    let headers = request.headers();
    let id = token(headers);
    if !state
        .store
        .lock()
        .unwrap()
        .current(id)
        .is_some_and(|s| s.verified)
    {
        return redirect("/");
    }
    web::CONTENT.response(headers)
}

async fn reset(State(state): State<Shared>, headers: HeaderMap, body: Bytes) -> Response {
    if let Err(status) = web::read_answer(&headers, &body) {
        return status.into_response();
    }
    let id = token(&headers);
    state.store.lock().unwrap().sessions.remove(id);
    let mut r = redirect("/");
    session_cookie(&mut r, "", 0, state.site.secure);
    r
}

fn app(state: Shared) -> Router {
    Router::new()
        .route("/", get(index))
        .route("/favicon.svg", get(web::favicon))
        .route("/captcha.png", get(captcha_image))
        .route("/verify", post(verify))
        .route("/content", get(content))
        .route("/reset", post(reset))
        .layer(DefaultBodyLimit::max(web::MAX_FORM_BYTES))
        .layer(middleware::from_fn_with_state(
            state.clone(),
            web::security_headers,
        ))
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
    axum::serve(
        listener,
        app(state).into_make_service_with_connect_info::<SocketAddr>(),
    )
    .with_graceful_shutdown(async {
        let _ = tokio::signal::ctrl_c().await;
    })
    .await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::body::{to_bytes, Body};
    use tower::ServiceExt;
    use web::render_challenge;

    const HTML: &str = include_str!("../pages/content.html");
    const CHALLENGE: &str = include_str!("../pages/challenge.html");

    async fn request(router: &Router, method: &str, path: &str, id: &str, body: &str) -> Response {
        let req = axum::http::Request::builder()
            .extension(ConnectInfo(SocketAddr::from(([127, 0, 0, 1], 8000))))
            .header(header::HOST, "localhost:8000")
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
            assert!(html.contains("Enter the 6 Characters."));
            assert!(html.contains("minlength=\"6\" maxlength=\"6\""));
            assert!(html.contains(&format!("--ticks: {CHALLENGE_TTL};")));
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
            cookie.contains(&format!("Max-Age={CHALLENGE_TTL}"))
                && cookie.contains("HttpOnly")
                && cookie.contains("SameSite=Strict")
        );
        assert!(!cookie.contains("Secure"));
        assert_eq!(challenge.headers()[header::CACHE_CONTROL], "no-store");
        let id = response_token(&challenge);
        let real = state
            .store
            .lock()
            .unwrap()
            .sessions
            .get(&id)
            .unwrap()
            .answer
            .clone()
            .unwrap();
        let html = to_bytes(challenge.into_body(), 100_000).await.unwrap();
        assert!(String::from_utf8_lossy(&html).contains("Enter the 6 Characters."));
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
            .contains("style-src 'sha256-"));
        assert_eq!(
            &to_bytes(content.into_body(), 100_000).await.unwrap()[..],
            HTML.replace("\r\n", "\n").as_bytes()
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
            let sessions = &mut state.store.lock().unwrap().sessions;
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
    async fn expired_answer_is_rejected_without_an_image_request() {
        let state = Arc::new(AppState::new(false, Difficulty::Motion));
        let mut old = Session::challenge("PRVAL3".into(), vec![0]);
        old.expires_at = Instant::now() - Duration::from_secs(1);
        state
            .store
            .lock()
            .unwrap()
            .sessions
            .insert("old".into(), old);
        let router = app(state.clone());
        let result = request(&router, "POST", "/verify", "old", "answer=prval3").await;
        assert_eq!(result.headers()[header::LOCATION], "/?error=captcha");
        assert!(state.store.lock().unwrap().sessions.is_empty());
    }

    #[tokio::test]
    async fn session_cap_and_refresh() {
        let state = Arc::new(AppState::new(false, Difficulty::Motion));
        let router = app(state.clone());
        {
            let sessions = &mut state.store.lock().unwrap().sessions;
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
        assert!(!state.store.lock().unwrap().sessions.contains_key("0"));
        assert_eq!(state.store.lock().unwrap().sessions.len(), MAX_SESSIONS);
    }
    #[test]
    fn render_limits_release_slots_and_preserve_existing_challenges() {
        let state = Arc::new(AppState::new(false, Difficulty::Motion));
        let ip = IpAddr::from([192, 0, 2, 1]);
        let reserve = || RenderSlot::reserve(state.clone(), ip, "");
        let slots: Vec<_> = (0..MAX_RENDERERS).map(|_| reserve().unwrap()).collect();
        assert!(matches!(reserve(), Err(Rejection::Busy)));
        drop(slots);
        for _ in MAX_RENDERERS..CHALLENGES_PER_MINUTE {
            drop(reserve().unwrap());
        }
        state
            .store
            .lock()
            .unwrap()
            .sessions
            .insert("kept".into(), Session::challenge("PRVAL3".into(), vec![1]));
        assert!(matches!(
            RenderSlot::reserve(state.clone(), ip, "kept"),
            Err(Rejection::Limited(1..=60))
        ));
        assert!(state.store.lock().unwrap().current("kept").is_some());
        drop(RenderSlot::reserve(state.clone(), IpAddr::from([192, 0, 2, 2]), "").unwrap());
        state.store.lock().unwrap().recent.get_mut(&ip).unwrap()[0] = Instant::now() - WINDOW;
        drop(reserve().unwrap());
        assert_eq!(state.store.lock().unwrap().rendering, 0);
    }

    #[tokio::test]
    async fn worker_probe_and_browser_origins() {
        let state = Arc::new(AppState::new(true, Difficulty::Motion));
        let router = app(state.clone());
        let probe = axum::http::Request::builder()
            .uri("/captcha.png")
            .header(header::HOST, "container")
            .body(Body::empty())
            .unwrap();
        let response = router.clone().oneshot(probe).await.unwrap();
        assert_eq!(response.status(), 404);
        assert_eq!(
            response.headers()[header::STRICT_TRANSPORT_SECURITY],
            "max-age=86400"
        );
        for (host, origin, site, expected) in [
            ("container", "https://andrewcanepa.com", "same-origin", 303),
            ("container", "null", "same-origin", 303),
            ("container", "null", "cross-site", 403),
            ("container", "https://example.org", "same-origin", 403),
            ("container", "https://andrewcanepa.com", "same-site", 403),
            ("localhost:65536", "null", "same-origin", 400),
            ("untrusted.invalid", "null", "same-origin", 400),
        ] {
            let req = axum::http::Request::builder()
                .method("POST")
                .uri("/reset")
                .header(header::HOST, host)
                .header(header::ORIGIN, origin)
                .header("sec-fetch-site", site)
                .body(Body::empty())
                .unwrap();
            let r = router.clone().oneshot(req).await.unwrap();
            assert_eq!(r.status(), expected);
            assert_eq!(r.headers()[header::X_FRAME_OPTIONS], "DENY");
            assert_eq!(r.headers()[header::REFERRER_POLICY], "no-referrer");
        }
        let mut headers = HeaderMap::new();
        let socket = IpAddr::from([127, 0, 0, 1]);
        headers.insert("cf-connecting-ip", HeaderValue::from_static("192.0.2.1"));
        headers.insert("x-forwarded-proto", HeaderValue::from_static("https"));
        headers.insert(header::HOST, HeaderValue::from_static("localhost"));
        assert_eq!(state.site.peer(&headers, socket), socket);
        headers.insert(header::HOST, HeaderValue::from_static("container"));
        assert_eq!(
            state.site.peer(&headers, socket),
            IpAddr::from([192, 0, 2, 1])
        );
    }

    #[tokio::test]
    async fn reject_invalid_forms_without_consuming_the_session() {
        let state = Arc::new(AppState::new(false, Difficulty::Motion));
        state
            .store
            .lock()
            .unwrap()
            .sessions
            .insert("valid".into(), Session::challenge("PRVAL3".into(), vec![1]));
        let router = app(state.clone());
        for path in ["/reset", "/verify"] {
            for (body, status) in [
                ("answer=x&answer=y", 400),
                ("answer=%ff", 400),
                (&"a".repeat(web::MAX_FORM_BYTES + 1), 413),
            ] {
                assert_eq!(
                    request(&router, "POST", path, "valid", body).await.status(),
                    status
                );
            }
            let req = axum::http::Request::builder()
                .method("POST")
                .uri(path)
                .header(header::HOST, "localhost")
                .header(header::COOKIE, format!("{COOKIE}=valid"))
                .header(header::CONTENT_TYPE, "text/plain")
                .body(Body::from("answer=PRVAL3"))
                .unwrap();
            assert_eq!(router.clone().oneshot(req).await.unwrap().status(), 415);
        }
        assert!(state.store.lock().unwrap().current("valid").is_some());
    }

    #[tokio::test]
    async fn cached_pages_have_matching_gzip_and_style_hashes() {
        use base64::engine::general_purpose::STANDARD;
        use flate2::read::GzDecoder;
        use sha2::{Digest, Sha256};
        use std::io::Read;
        for page in [&web::CHALLENGE, &web::RETRY, &web::CONTENT] {
            let mut headers = HeaderMap::new();
            headers.insert(
                header::ACCEPT_ENCODING,
                HeaderValue::from_static("gzip;q=0"),
            );
            let r = page.response(&headers);
            assert!(!r.headers().contains_key(header::CONTENT_ENCODING));
            let policy = r.headers()[header::CONTENT_SECURITY_POLICY]
                .to_str()
                .unwrap()
                .to_owned();
            let raw = to_bytes(r.into_body(), 100_000).await.unwrap();
            let css = std::str::from_utf8(&raw)
                .unwrap()
                .split_once("<style>")
                .unwrap()
                .1
                .split_once("</style>")
                .unwrap()
                .0;
            let hash = STANDARD.encode(Sha256::digest(css.as_bytes()));
            assert!(policy.contains(&format!("style-src 'sha256-{hash}'")));
            assert!(policy.contains("script-src 'none'") && !policy.contains("unsafe-inline"));
            headers.insert(
                header::ACCEPT_ENCODING,
                HeaderValue::from_static("br, gzip;q=0.8"),
            );
            let r = page.response(&headers);
            assert_eq!(r.headers()[header::CONTENT_ENCODING], "gzip");
            assert_eq!(r.headers()[header::VARY], "Accept-Encoding");
            let gz = to_bytes(r.into_body(), 100_000).await.unwrap();
            let mut decoded = Vec::new();
            GzDecoder::new(&gz[..]).read_to_end(&mut decoded).unwrap();
            assert_eq!(decoded, raw);
        }
        let router = app(Arc::new(AppState::new(false, Difficulty::Motion)));
        let r = request(&router, "GET", "/favicon.svg", "", "").await;
        assert_eq!(r.status(), 200);
        assert_eq!(r.headers()[header::CONTENT_TYPE], "image/svg+xml");
    }
}
