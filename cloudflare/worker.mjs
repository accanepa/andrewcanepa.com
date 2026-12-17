import { DurableObject } from "cloudflare:workers";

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
    this.starting ??= this.ready().finally(() => { this.starting = undefined; });
    await this.starting;
    const url = new URL(request.url);
    url.protocol = "http:";
    url.host = "container";
    const forwarded = new Request(url, request);
    forwarded.headers.delete("host");
    return this.ctx.container.getTcpPort(8080).fetch(forwarded);
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.protocol !== "https:") {
      url.protocol = "https:";
      return Response.redirect(url.href, 308);
    }
    const stub = env.APP.getByName("portfolio");
    return stub.fetch(request);
  }
};
