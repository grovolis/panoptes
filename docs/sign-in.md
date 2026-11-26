# Signing in

Panoptes has one account. You sign in with your password and a code from your authenticator app, or a recovery code. This page is for the owner: what passkeys add to that and where they work, how to add and remove them, what stays the way back if you lose one, and how to serve the hub over HTTPS so that they can be used.

## Passkeys

A passkey is a key your phone, laptop or security key keeps and unlocks with a fingerprint, a face or a PIN. Panoptes accepts passkeys for the convenience of not typing a six-digit code, above all on a phone. They are additional: the password and the authenticator code keep working beside them.

A passkey can be used in two ways:

- **Alone.** Once at least one passkey is kept for the address you are on, the sign-in page leads with **Sign in with a passkey**. Your device asks you to unlock it, and you are signed in with no user name, password or code.
- **In place of the code.** On the password form, **Use a passkey instead** replaces the code. You give your user name and password, your device asks you to unlock the passkey, and both are checked together, so that Panoptes never says that the password was right before the second factor has been.

Panoptes asks the device to verify you (a fingerprint, a face, a PIN or a pattern) every time, and refuses a passkey that was used without it. A passkey that only needed a touch, as some security keys do without a PIN, is not accepted.

Passkeys go through the same limits as the password form. Each failed attempt counts against the client's address (a ceremony that took longer than five minutes, or was dropped while the hub restarted, is refused with "That took too long. Try again." and counts nothing), a locked address is refused even with the right passkey, and the limit on failures from all addresses applies. See [Signing in](../SECURITY.md#signing-in) in the security policy.

### Where passkeys work

A passkey needs the hub served over **HTTPS at a hostname**, such as `https://hub.example.test`, or at `localhost`. Browsers do not offer passkeys over plain HTTP, and none can be made for an IP address. Where passkeys cannot work, the account page says so in one sentence and offers none, and the sign-in page is as it always was.

A passkey belongs to the hostname it was made at, and works only there. One made at `https://hub.example.test` does not work at `https://other.example.test`, at the hub's address as an IP, or at the same hub through another name, and moving the hub to a new name leaves its passkeys behind. A passkey is tied to the hostname alone, so the same hostname on another port finds the same passkeys.

The sign-in page offers a passkey only when one was made for the hostname you are visiting, so that it never leads with a button that cannot work. The account page lists every passkey, and marks each one made at another address with "Made at another address; it works there." Those stay until you remove them. Your password and code work wherever the hub is reached.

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

If you have lost the authenticator as well, `panoptes reset-2fa` in the container replaces it and **deletes every passkey**, since a device that held an authenticator may have held a passkey too. You add passkeys again afterwards. `panoptes reset-password` changes the password and **keeps** the passkeys. Both end every session, and both run inside the container, as the README describes.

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

The hub itself reads the forwarded headers, as of this version, where it used to leave that to Uvicorn. `PANOPTES_TRUSTED_PROXIES` is parsed and refused as before and behaves the same: the client's address is the rightmost `X-Forwarded-For` entry that is not one of the trusted addresses, the scheme comes from `X-Forwarded-Proto`, both only on connections from the trusted addresses, and nothing is trusted when it is unset. Nothing about a running install changes. [SECURITY.md](../SECURITY.md#signing-in) has the details of what to trust, and why to remove the hub's `ports` when the proxy reaches it over the Compose network.
