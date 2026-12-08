# BRIDGE-TLS: verified TLS to IP-pinned HTTPS upstreams

Defect (wiki/status/finish-line/evidence/L-agy-run1-diagnosis.md): `BridgeProxy` pins each
route's upstream host to an IP at `start()` (anti-DNS-rebinding) and `_forward` then opens
`http.client.HTTPSConnection(<pinned IP>, port)`. TLS uses the IP as SNI and as the name to
verify, so a real HTTPS upstream presents a certificate for its hostname, verification fails
and every HTTPS route returns 502.

These tests are locked. They run offline: a throwaway CA and leaf certificates generated at
test time with the `cryptography` package, TLS servers on 127.0.0.1, a test resolver that maps
the made-up name `upstream.test` to `127.0.0.1`. Routes use `local=True` so the loopback pin
is allowed. If `cryptography` cannot be imported the whole folder skips.

## Seam: `upstream_ssl_context`

- `BridgeProxy.__init__` takes a keyword-only `upstream_ssl_context: ssl.SSLContext | None = None`.
- `None` means `ssl.create_default_context()` (system trust store, `CERT_REQUIRED`,
  `check_hostname=True`).
- The context in use is exposed as the attribute `proxy.upstream_ssl_context` (the given object
  itself when one is given).
- The seam cannot turn verification off:
  - At construction, a context whose `verify_mode` is not `ssl.CERT_REQUIRED` or whose
    `check_hostname` is not `True` raises `ValueError` (this includes `CERT_OPTIONAL`, a
    server-side context, and `ssl._create_unverified_context()`). This applies even when every
    route is plain http.
  - A value that is not an `ssl.SSLContext` raises `TypeError` or `ValueError`.
  - If verification is switched off on the context after construction (`check_hostname = False`,
    `verify_mode = CERT_NONE`), a request on an https route is still refused with 502 and no
    request bytes reach the upstream. (The proxy re-checks the context before each TLS
    connection, or does not depend on the caller's object staying unchanged; either passes.)

## Behaviour of an https route (no `upstream_opener`)

1. The TCP connection goes to the IP pinned at `start()`. The resolver is called once per
   route at start and never again; the system resolver is never asked for the route hostname
   while forwarding (the tests make `socket.getaddrinfo("upstream.test")` fail and record it).
2. TLS sends SNI = the route's hostname (`urlsplit(upstream_base).hostname`) and verifies the
   certificate chain against the context's trust and the hostname against that name.
3. The `Host` header sent upstream is the original netloc of `upstream_base` (with the port
   when one is given). The route's base path is kept. The injected key header is sent.
4. A certificate that is trusted and valid for the hostname succeeds end to end: status and
   JSON body forwarded, SSE streamed byte-for-byte, metering unchanged (`tokens_used` from the
   reported usage replaces the reservation; `response_bytes` equals the bytes sent).
5. Refused: a certificate for another name, a self-signed one, one valid only for the IP
   (`SAN IP:127.0.0.1`), an expired one, and (with the default context) one from a CA outside
   the system store. In every case: the client gets 502; the upstream receives no request line,
   header, injected key or body (its HTTP handler never runs); the 502 body carries neither
   the key nor the slot token; the request counts as forwarded and its reservation is settled
   at the reserved amount as today (`tokens_used == declared`). A refusal does not affect later
   requests to a good upstream.
6. An https route whose host is an IP literal verifies against that IP (no resolver call;
   `Host` is `IP:port`).

## Unchanged

- http routes: plaintext to the pinned IP, `Host` = original netloc, no hostname DNS lookup,
  whether or not `upstream_ssl_context` is given.
- `upstream_opener`: still called as `opener(pinned_ip, port)` (positional, nothing else) for
  https routes too, and its connection is used as is (no TLS wrapping by the proxy).
- The earlier locked bridge suites (p1b, p2_isolation, bridge1, p3_bind, p4a, p4a2, p4c,
  adp1b) stay green.
