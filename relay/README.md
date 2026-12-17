# bouse relay

A tiny Cloudflare Worker (free plan) that bouse uses to:

1. **find your laptop**: the phone and laptop meet in a "room" named after a hash of your QR key, and
2. **carry the mouse through** when a network (campus Wi-Fi, phone data) blocks a direct connection.

Everything passing through is encrypted end to end with the key from your QR code; the relay can't read it.

Deploy: `npx wrangler deploy` from this folder.
