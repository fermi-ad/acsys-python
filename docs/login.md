# ACSys local sign-in

Install the CLI dependencies with `pip install 'acsys[login]'` (from a checkout: `pip install '.[login]'`). Use only the values supplied by your deployment owner:

```sh
export ACSYS_AUTH_ISSUER='https://keycloak.example.invalid/realms/example'
export ACSYS_AUTH_CLIENT_ID='owner-provided-public-client-id'
# Set ACSYS_AUTH_SCOPE only if instructed (space-separated, no offline_access).
acsys login
acsys auth status
acsys logout
```

There is no default issuer or client. `login` opens your system browser; enter credentials only on the approved Keycloak site. The public client uses authorization code + PKCE S256 and receives the result at `http://127.0.0.1:<ephemeral-port>/acsys/callback`, with a five-minute deadline. Run it on the same machine as the browser. No password, client secret, device flow, or callback copy/paste is supported. Discovery and token exchange require trusted HTTPS on the issuer's origin, without redirects or environmental proxies or CA overrides.

### Admin-approved fixed callback (opt-in)

If your Keycloak administrator approves a fixed callback for your public client, configure the client with the exact redirect URI `http://localhost:60000/acsys/callback`. For the ACSys demo, use the following values **only with administrator approval**:

```sh
export ACSYS_AUTH_ISSUER='https://ad-auth.fnal.gov/realms/acsys'
export ACSYS_AUTH_CLIENT_ID='flutter-pkce'
export ACSYS_AUTH_REDIRECT_URI='http://localhost:60000/acsys/callback'
acsys login
```

`ACSYS_AUTH_REDIRECT_URI` accepts only that exact URI; an empty value is invalid. Unset it to use the default ephemeral callback. In fixed mode, ACSys listens only on `127.0.0.1:60000` and expects the browser's `Host` header to be `localhost:60000`. The browser must be able to reach `localhost` over IPv4. If the port is already in use, login fails without opening the browser or falling back to another port. Free the port before retrying. Both modes use the same PKCE S256 and callback state validation.

### Local credentials

Only the bearer access token and its expiration are saved, in one OS credential entry per issuer/client pair (Linux Secret Service or macOS Keychain; other platforms are not currently supported). A supported, accessible keyring is required; there is no file fallback. A successful login replaces the entry. Refresh and ID tokens are not saved; sign in again after expiration. `auth status` checks only presence and local expiry (exit 0 for unexpired, 1 for absent/expired, 2 for configuration or operation errors). `logout` removes the same local entry and does not contact Keycloak, revoke issued tokens, or clear browser SSO. Use the same issuer/client configuration to remove an entry before switching deployments.

**Deployment decisions still needed:** Keycloak owners must approve the actual issuer, public client and standard flow, enforce S256, approve the exact fixed callback or the default loopback host/path with variable ports without broad redirect wildcards, and choose scopes, audience, entitlements, consent/MFA, and token lifetime. Confirm that discovery advertises S256 and the required endpoints. This CLI does not attach credentials to GraphQL, ACNET, or settings. Before any integration, service owners must agree what login grants, where and how to validate and enforce tokens, how to protect every bearer hop, and what expiry, revocation, and active sessions mean. See [the separate integration proposal](login-design.md) for those open questions.

Offline verification from a checkout: install `'.[login,graphql,test]'` and run `python -m pytest -q`. The login tests mock Keycloak and the OS credential store.
