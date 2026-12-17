import { DurableObject } from "cloudflare:workers";

// Enforce the public transport at the Worker. Never use client supplied proxy
// headers to decide whether a visitor connected over HTTPS.
const HSTS = "max-age=86400";

function rejectHttp() {
  return new Response(null, {
    status: 403,
    headers: { "Cache-Control": "no-store" }
  });
}

export class Portfolio extends DurableObject {
  async ready() {
    const app = this.ctx.container;
    if (!app.running) {
      app.start({image: app.images.base, instance: "lite", enableInternet: false});
    }
    await app.setInactivityTimeout(300000);
    const port = app.getTcpPort(8080);
    for (let i = 0; i < 100; i++) {
      try {
        // Without a session this endpoint returns 404 and creates no challenge.
        const probe = await port.fetch("http://container/captcha.png", {
          signal: AbortSignal.timeout(1000)
        });
        await probe.body?.cancel();
        if (probe.status === 404) return;
      } catch { /* Wait for Axum to bind. */ }
      await scheduler.wait(200);
    }
    throw new Error("Axum did not become ready");
  }

  async fetch(request) {
    const url = new URL(request.url);
    if (url.protocol !== "https:") return rejectHttp();

    this.starting ??= this.ready().finally(() => { this.starting = undefined; });
    await this.starting;

    // Only the private container binding may use this HTTP endpoint.
    url.protocol = "http:";
    url.host = "container";
    url.port = "";
    const forwarded = new Request(url, request);
    forwarded.headers.delete("host");
    forwarded.headers.delete("forwarded");
    forwarded.headers.delete("x-forwarded-host");
    forwarded.headers.delete("x-forwarded-port");
    forwarded.headers.set("x-forwarded-proto", "https");
    // Let the browser process the application's redirects and session cookies.
    return this.ctx.container.getTcpPort(8080).fetch(forwarded, { redirect: "manual" });
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.protocol !== "https:") return rejectHttp();

    try {
      const upstream = await env.APP.getByName("portfolio").fetch(request);
      const location = upstream.headers.get("Location");
      if (location && new URL(location, url).protocol !== "https:") {
        await upstream.body?.cancel();
        throw new Error("Unsafe redirect");
      }
      const response = new Response(upstream.body, upstream);
      response.headers.set("Strict-Transport-Security", HSTS);
      return response;
    } catch {
      return new Response("Service unavailable.", {
        status: 503,
        headers: {
          "Strict-Transport-Security": HSTS,
          "Cache-Control": "no-store"
        }
      });
    }
  }
};
