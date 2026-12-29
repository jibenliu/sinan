# TLS certificates

Put the public certificate chain and private key here (ignored by git):

```bash
cd deploy
mkdir -p certs && chmod 700 certs
cp /path/to/fullchain.pem certs/fullchain.pem
cp /path/to/privkey.pem certs/privkey.pem
chmod 600 certs/privkey.pem
```

`certs/` is mounted read-only at `/etc/caddy/certs` inside the Caddy
container. `AC_TLS_CERT_FILE` and `AC_TLS_KEY_FILE` in `deploy/.env` default
to `/etc/caddy/certs/fullchain.pem` and `/etc/caddy/certs/privkey.pem`.

Requirements:

- the certificate must cover `AC_PUBLIC_HOST` (SAN, not only CN);
- the full chain must be included in `fullchain.pem` (leaf first, then
  intermediates);
- the key must be an unencrypted PEM private key (Caddy cannot prompt for a
  passphrase);
- both files must be readable by the Caddy container user.

Certificates may come from a corporate CA, a public CA (for example via an
external ACME client such as certbot) or an internal PKI. `preflight.py`
checks expiry, hostname coverage and that the key matches the certificate
when `openssl` is available.

Renewal: replace the two files and reload Caddy without interrupting traffic:

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env \
  exec caddy caddy reload --config /etc/caddy/Caddyfile
```

Caddy does not run ACME itself in this stack; keep certificate issuance and
renewal in your existing PKI/ACME workflow. See `deploy/README.md`.
