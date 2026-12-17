#!/usr/bin/env bash
set -euo pipefail
: "${CLOUDFLARE_API_TOKEN:?Missing production token}"
: "${CLOUDFLARE_ACCOUNT_ID:?Missing account ID}"
[[ "$CLOUDFLARE_ACCOUNT_ID" =~ ^[a-fA-F0-9]{32}$ ]]
image="canepa-portfolio:$GITHUB_SHA"
registry="registry.cloudflare.com/$CLOUDFLARE_ACCOUNT_ID/canepa-portfolio"
wrangler containers push "$image"
digest=$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$registry:$GITHUB_SHA" |
  grep -E "^registry[.]cloudflare[.]com/$CLOUDFLARE_ACCOUNT_ID/canepa-portfolio@sha256:[0-9a-f]{64}$" | head -1)
test -n "$digest"
jq --arg image "$digest" '.containers[0].images.base.image = $image' config.json > wrangler.json
wrangler deploy --config wrangler.json
