# Signing in

Panoptes has one account. You sign in with your password and a code from your authenticator app, or a recovery code. This page is for the owner: what passkeys add to that and where they work, how to add and remove them, what stays the way back if you lose one, how to serve the hub over HTTPS so that they can be used, and how to let a proxy that already signs you in, such as Authelia, sign you in to Panoptes as well.

## Passkeys

A passkey is a key your phone, laptop or security key keeps and unlocks with a fingerprint, a face or a PIN. Panoptes accepts passkeys for the convenience of not typing a six-digit code, above all on a phone. They are additional: the password and the authenticator code keep working beside them.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/sign-in-dark.png">
  <img src="images/sign-in-light.png" alt="The sign-in page, leading with Sign in with a passkey." width="480">
</picture>

A passkey can be used in two ways:

- **Alone.** Once at least one passkey is kept for the address you are on, the sign-in page leads with **Sign in with a passkey**. Your device asks you to unlock it, and you are signed in with no user name, password or code.
- **In place of the code.** On the password form, **Use a passkey instead** replaces the code. You give your user name and password, your device asks you to unlock the passkey, and both are checked together, so that Panoptes never says that the password was right before the second factor has been.

Panoptes asks the device to verify you (a fingerprint, a face, a PIN or a pattern) every time, and refuses a passkey that was used without it. A passkey that only needed a touch, as some security keys do without a PIN, is not accepted.

Passkeys go through the same limits as the password form. Each failed attempt counts against the client's address (a ceremony that took longer than five minutes, or was dropped while the hub restarted, is refused with "That took too long. Try again." and counts nothing), a locked address is refused even with the right passkey, and the limit on failures from all addresses applies. See [Signing in](../SECURITY.md#signing-in) in the security policy.

### Where passkeys work

A passkey needs the hub served over **HTTPS at a hostname**, such as `https://hub.example.test`, or at `localhost`. Browsers do not offer passkeys over plain HTTP, and none can be made for an IP address. Where passkeys cannot work, the account page says so in one sentence and offers none, and the sign-in page is as it always was.

A passkey belongs to the hostname it was made at, and works only there. One made at `https://hub.example.test` does not work at `https://other.example.test`, at the hub's address as an IP, or at the same hub through another name, and moving the hub to a new name leaves its passkeys behind. A passkey is tied to the hostname alone, so the same hostname on another port finds the same passkeys.

The sign-in page offers a passkey only when one was made for the hostname you are visiting, so that it never leads with a button that cannot work. The account page lists every passkey, and marks each one made at another address with "Made at another address; it works there." Those stay until you remove them. Your password and code work wherever the hub is reached.

On the public port a connector signs in through (see [docs/mcp.md](mcp.md#signing-in-through-oauth)), the host name is `PANOPTES_PUBLIC_URL`'s, so a passkey made at the hub's own address is not offered there, and the account page, where passkeys are made, is not served there. Sign in there with your password and a code from your authenticator, or a recovery code; allowing the connector then asks for your password again.

### Adding a passkey

1. Sign in, and open **Settings**, then **Account and security**.
2. In **Passkeys**, choose **Add a passkey**, enter your password and choose **Continue**. Adding asks for the password for the same reason that making new recovery codes does: a session left open on a shared screen should not be enough to add a way in.
3. Your device asks for the passkey it will keep. Unlock it.
4. Name it, so that you can tell your passkeys apart. Panoptes suggests the kind of device, such as "Mac", or "Passkey" when it cannot tell. A name is 1 to 60 characters, and is refused if it looks like a token, an address or another secret, since it is stored and shown as plain text.

You can keep at most ten passkeys. One browser and authenticator keeps one passkey for the hub: when you add another from a device that already holds one, the browser refuses with "This device already has a passkey for Panoptes". To replace it, remove the old one first.

**Rename** changes a name and asks for nothing more. Each passkey is listed with when it was added and when it was last used.

### Removing a passkey

Choose **Remove** beside it and enter your password and either a code from your authenticator, a recovery code or **another** passkey. Removing asks for more than adding since it is the step an attacker with your session would use to take your passkeys away, and the passkey you are removing does not count as proof: it may be the one that was lost.

When you confirm with another passkey, your device is not asked to offer the one being removed.

Removing the last passkey leaves the password and code exactly as they were, and the page says so.

A passkey removed in Panoptes, or one abandoned before it was named, stays on the device until it is deleted there, in the device's passkey settings.

### If you lose a passkey, or the device that held it

Your password, your authenticator's code and your recovery codes are the way back, whatever happens to your passkeys, and Panoptes never asks for a passkey in their place. Sign in with them and remove the passkey from the account page.

If you have lost the authenticator as well, `panoptes reset-2fa` in the container replaces it and **deletes every passkey**, since a device that held an authenticator may have held a passkey too. You add passkeys again afterwards. `panoptes reset-password` changes the password and **keeps** the passkeys. Both end every session and every grant for programs, and both run inside the container, as the README describes.

## Serving the hub over HTTPS

Panoptes itself serves plain HTTP and expects a reverse proxy to provide HTTPS, so for passkeys the proxy needs a name and a certificate. Any reverse proxy will do. Three things must be right, and when the hub refuses a request because one of them is not, its log says which, once:

- Browsers reach the proxy at a hostname over HTTPS, for example `https://hub.example.test`.
- The proxy passes on the original `Host` header, since the passkey belongs to that hostname and the page's origin is compared with it.
- The proxy sends `X-Forwarded-Proto` and `X-Forwarded-For`, and the hub is told to believe them by setting `PANOPTES_TRUSTED_PROXIES` to the proxy's address.

Caddy does all of it with one line:

```
hub.example.test {
    reverse_proxy panoptes:7266
}
```

The hub reads the forwarded headers itself, rather than leaving them to Uvicorn. With `PANOPTES_TRUSTED_PROXIES` set, the client's address is the rightmost `X-Forwarded-For` entry that is not one of the trusted addresses, the scheme comes from `X-Forwarded-Proto`, both only on connections from the trusted addresses, and nothing is trusted when it is unset. [SECURITY.md](../SECURITY.md#signing-in) has the details of what to trust, and why to remove the hub's `ports` when the proxy reaches it over the Compose network.

To have the hub answer only to its own names, set `PANOPTES_ALLOWED_HOSTS` to them, separated by commas, for example `hub.example.test,192.0.2.5`. A request whose `Host` header names anything else is refused with 421 before anything else reads it, which keeps a page on another name that has been made to resolve to the hub (DNS rebinding) from reaching even the routes that need no sign-in. `localhost`, `127.0.0.1` and `::1` are always answered, for the container's own health check. Unset, the hub answers to any name. A port in a name is ignored, and case does not matter.

## Signing in through a proxy

If a reverse proxy already authenticates you, with Authelia, Authentik or the like, it can tell Panoptes who you are, and you are signed in with no password or code. This is off until you turn it on, and it adds to the other ways in rather than replacing them: the password, the code and any passkeys keep working at the hub itself.

### How it works

The proxy checks you in with its own login, then passes your request on with two additions. One is a header that names the user, such as `Remote-User: owner`. The other is a secret that only the proxy and Panoptes know, in `X-Panoptes-Proxy-Secret`. Panoptes signs you in when all of these hold:

- the connection comes from an address in `PANOPTES_TRUSTED_PROXIES`;
- the request carries the secret, compared in constant time, exactly once;
- the user header is there exactly once, and its value, with surrounding whitespace trimmed, is the account's user name, letter for letter and in the same case. The password form ignores case in the user name, but a name from a proxy is not forgiven: `Owner` is not `owner`.

Without an account yet, the header does nothing, and the first-start setup goes on as usual. Make the account with the user name your proxy knows you by.

### Turning it on

Set all three, in the hub's environment. None can be set from the web app.

| Setting | What it is |
| --- | --- |
| `PANOPTES_PROXY_USER_HEADER` | The header that names the user, for example `Remote-User`. A header name's characters only (letters, digits and hyphens), and not one Panoptes uses itself: `Host`, `Cookie`, `Origin`, `Authorization`, `Content-Type`, `Content-Length`, `X-CSRF-Token`, the secret's own header or any `X-Forwarded-` header. |
| `PANOPTES_PROXY_SECRET` | At least 32 printable ASCII characters. The proxy sends it in `X-Panoptes-Proxy-Secret`. |
| `PANOPTES_TRUSTED_PROXIES` | The proxy's address or network, as for [serving the hub over HTTPS](#serving-the-hub-over-https). |

Make a secret with `openssl rand -hex 32`, which gives 64 characters, and put it where both the hub and the proxy can read it, such as an `.env` file next to the Compose file that is not kept in version control. The hub never writes it to its log, the database or an answer.

With the user header or the secret set but not all three right (the header missing, reserved or malformed, the secret too short or not printable ASCII, or no trusted proxies), the hub starts with header sign-in off, logs one warning that names what is missing and never a value, and `panoptes doctor` fails its `sign-in` check with the fix. Two cases are not half set up and give no warning. `PANOPTES_TRUSTED_PROXIES` alone is the plain reverse proxy of the section above. `PANOPTES_PROXY_SECRET` with `PANOPTES_TRUSTED_PROXIES` and no user header leaves header sign-in off and has the hub believe the forwarded headers only from a proxy that sends the secret, and the check is `ok` and says "Sign-in through a proxy is off; forwarded headers need the proxy's secret." A secret set this way must still be valid, or the check fails and names what is wrong with it, since it would gate nothing. With all three right, the check is `ok` and names the header, never the secret.

```yaml
services:
  panoptes:
    environment:
      PANOPTES_TRUSTED_PROXIES: 172.18.0.2
      PANOPTES_PROXY_USER_HEADER: Remote-User
      PANOPTES_PROXY_SECRET: ${PANOPTES_PROXY_SECRET}
```

### Why the secret

A trusted address alone is not proof of a proxy. Anything else on the same Docker network can reach the hub from an address inside it, and so can the Docker host: a connection from the host itself, and on some setups every connection to a published port, reaches the container from the network's gateway address, which lies inside a network such as `172.18.0.0/16` that you trusted as a whole. Anyone who can make that connection could send `Remote-User: owner` themselves. The secret closes that, since only the proxy has it.

Once a valid secret is set, even before the other two settings are, the hub believes `X-Forwarded-For` and `X-Forwarded-Proto` only from a trusted address that also sends the secret, for the same reason: nobody else on the host can name another client's address to step round the lockout.

A request that carries the user header without the right secret, or from an address that is not a trusted proxy, is treated as any other request. Its user header is ignored, it gets the normal sign-in page, and the hub logs one warning at most once a minute, naming the header and never its value. Nothing is counted against anyone's lockout for these checks, so no one on the proxy's network can lock you out, or lock the password form, by sending bad ones.

### Caddy

This puts Authelia in front of the hub with Caddy. `forward_auth` asks Authelia about each request and, when it says yes, copies `Remote-User` onto the request. Caddy runs `forward_auth` before `request_header` whatever order you write them in, so a `request_header` line beside it would delete the very header `forward_auth` had just set. A `route` block keeps the order as written, and the two removals come first so that a header a client sent is gone before Authelia's is added.

```
hub.example.test {
    route {
        request_header -Remote-User
        request_header -X-Panoptes-Proxy-Secret

        forward_auth authelia:9091 {
            uri /api/authz/forward-auth
            copy_headers Remote-User
        }

        reverse_proxy panoptes:7266 {
            header_up X-Panoptes-Proxy-Secret {env.PANOPTES_PROXY_SECRET}
        }
    }
}
```

Caddy reads `{env.PANOPTES_PROXY_SECRET}` from its own environment, so give the Caddy container the same value you gave the hub. Caddy already passes on `Host`, `X-Forwarded-For` and `X-Forwarded-Proto`. Here `authelia:9091` is Authelia's address and `/api/authz/forward-auth` is its endpoint in version 4.38 and later; use the one your version documents.

### Traefik

With Traefik, a `forwardAuth` middleware asks Authelia, and a `headers` middleware adds the secret. `authResponseHeaders` copies `Remote-User` from Authelia's answer onto the request and replaces any copy a client sent, so no separate removal is needed for it. Put the middleware that adds the secret after the one that asks Authelia. These are labels on the Panoptes service in Compose, whose `${PANOPTES_PROXY_SECRET}` Compose fills in from its environment or `.env` file:

```yaml
services:
  panoptes:
    labels:
      traefik.enable: "true"
      traefik.http.routers.panoptes.rule: Host(`hub.example.test`)
      traefik.http.routers.panoptes.tls: "true"
      traefik.http.routers.panoptes.middlewares: authelia,panoptes-secret
      traefik.http.services.panoptes.loadbalancer.server.port: "7266"
      traefik.http.middlewares.authelia.forwardauth.address: http://authelia:9091/api/authz/forward-auth
      traefik.http.middlewares.authelia.forwardauth.authResponseHeaders: Remote-User
      traefik.http.middlewares.panoptes-secret.headers.customRequestHeaders.X-Panoptes-Proxy-Secret: ${PANOPTES_PROXY_SECRET}
```

`customRequestHeaders` sets the header, replacing any a client sent. Traefik passes on `Host` and sets `X-Forwarded-For` and `X-Forwarded-Proto` itself; list its address in `PANOPTES_TRUSTED_PROXIES`.

### What a proxy session is

- **It opens when the page reads who is signed in.** That is the first thing the page asks for, so it is the request that opens a proxy session and hands the page its token. Any other request with no session goes on signed out, and the page, told so, asks again and is signed in. A page on another site that makes your browser send a change through the proxy opens nothing.
- **It lasts only while the proxy vouches for it.** Every request on the session must come through the proxy with the secret and the same name. A request that reaches the hub without the proxy's word, or with another user's name, ends the session at once and is treated as signed out. While you are signed out of Authelia, the proxy lets nothing through to Panoptes, so the next request that gets there is one that ends the session. The session's own limits still apply: 72 hours without use, 30 days in all. Requests outside `/api/`, such as for the page's files, neither open a session nor end one.
- **Panoptes's own Sign out is not offered.** The proxy would sign you straight back in, so the account page says to sign out there. **Sign out everywhere** still ends the sessions in other browsers and keeps this one, and says so.
- **Changing the account asks for a code or a passkey.** You may never have known the password, so changing it, making new recovery codes and adding a passkey ask for a code from your authenticator, a recovery code or a passkey in place of it. Removing a passkey asks for a code or another passkey, and nothing else. Changing the password ends every other session and keeps this one. A wrong code or passkey is refused with "The code or passkey is not right." and counts as a failure for your address, as a wrong password does. Only header checks never count.
- **A name that does not match** is not signed in. If your proxy vouches for `Owner` and the account is `owner`, the sign-in page says that your proxy signed you in as a user Panoptes does not have, and that the name in the header must match the account's user name exactly. Nothing is counted, and the password form is below it.

### The way back

A session opened by your password or a passkey is never touched by any of this, and a request that reaches the hub directly, without the proxy, gets the normal sign-in page. So if the proxy or Authelia breaks, reach the hub without it and sign in with your password and code.

That needs a route to the hub that skips the proxy's login. Either keep a published port for yourself, bound to `127.0.0.1` or to your LAN and nowhere wider, or put a second hostname on the proxy with no `forward_auth`.

The second hostname must still send the secret. Once the secret is set, the hub believes `X-Forwarded-Proto` only from a proxy that sends it, so without it the hub would take that hostname's requests for plain HTTP and refuse every change the page asks for, the sign-in among them. With the secret and no user header, its requests are believed and no name is ever vouched for, so you sign in with your password and code. Remove any user header and secret a client sent, as on the main hostname, so that only the proxy's own secret reaches the hub:

```
hub-direct.example.test {
    route {
        request_header -Remote-User
        request_header -X-Panoptes-Proxy-Secret

        reverse_proxy panoptes:7266 {
            header_up X-Panoptes-Proxy-Secret {env.PANOPTES_PROXY_SECRET}
        }
    }
}
```

Keep this hostname to yourself, as you would the published port: anyone who reaches it gets the sign-in page, as at the hub itself. A passkey made at the main hostname does not work here, since it belongs to the hostname it was made at.

## Allowing an assistant

When an assistant signs in through OAuth, Panoptes asks you on `/connect` whether to let it in, as [docs/mcp.md](mcp.md#signing-in-through-oauth) describes. The page needs you signed in, and you may sign in on it part way through, since the request waits in your browser for ten minutes. **Allow** confirms who you are again, as making a token does: your password, or on a session your proxy opened a code or a passkey. On the public port a proxy signs nobody in, so sign in there with your password and a code, and confirm with your password. `pan login` signs `pan` in the same way, opening `/connect` in your browser from the terminal (see [docs/mcp.md](mcp.md#signing-in)). The Panoptes app on iPhone does too, in the sign-in sheet iPhone opens, which keeps the request only over HTTPS (see [docs/mcp.md](mcp.md#the-panoptes-app)). Where the hub has both a public address and `PANOPTES_LAN_URL`, sign a program in at the address of the side it runs on, since its grant works only there. Each grant made this way is listed on the Access page, where you revoke it; `reset-password`, `reset-2fa` and `panoptes restore` end it with every other grant, and delete every code not yet exchanged.
