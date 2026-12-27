# Rooster TV Connect for Kodi 1.10.8 preview

The background service registers Kodi as a receiver. Open Rooster TV Connect from the root menu to display a short-lived pairing code, choose a TV, send the current stream, play an exact item using TV sources, or use playback controls. Same-account TVs appear without a code. Guests pair with the TV code. A signed-in guest supplies their own active profile; receiver history uses the Connect event path and never the household legacy progress writer. Guest exit retains a neutral guest gate until a household profile is selected locally, including its PIN when configured.

The receiver fetches direct HTTPS HLS/file media. It does not relay or transcode video. Playback replacement and guest host-source use require local TV approval. The remote cannot synthesize navigation/approval button presses. Disconnect suspends autoplay while the current item continues. Natural end is reported from Kodi's callback; stop/error never authorizes next. A fresh five-second sender confirmation is required for automatic advance. The sender must keep its originating profile and account, stay in the remote UI, and enable autoplay.

Settings contain an independent Connect category with receiver enable/name, autoplay, and title/time stream-information controls. Account/profile changes invalidate receiver credentials. Tokens stay in memory; the installation secret is stored in Kodi's private addon profile directory. Source URLs are held in the existing playback profile storage and a bounded exact lookup cache; they are not printed in logs or sent to unrelated endpoints.

## Deliberate preview limits

- Kodi device playback, guest pairing, and cross-platform tests have not run in this Windows source environment.
- Play using TV resolves only a previously opened exact item in a maximum 24-entry cache, with a ten-minute index lifetime and descriptor expiry. It never downloads a whole playlist or silently substitutes a similar item. Missing/expired exact matches return an error; use Send current stream instead.
- Early lookup currently supports authoritative addon episode metadata when the original player recorded its source. It begins within 120 seconds of the end after halfway, performs at most two lookups, skips future-dated episodes, and rechecks session/item/profile before registering a successor. Xtream/server/M3U successor discovery is not implemented here yet.
- Guest personal streams may advance with fresh sender consent. Guest use of host sources cannot automatically advance.
- Up to 128 watch events retry during temporary network failure while the process lives. Crash/restart delivery is not durable; a native credential-backed event journal remains a follow-up.
- The sender's remote UI must remain open for autoplay. Closing it releases control and ends its authorization for another item.
- AirPlay and Chromecast are separate external routes; this addon implements Rooster TV Connect, not those device protocols.

## Verification and release

Run `python -m unittest discover -p "test_*.py"`. The existing reusable workflow runs tests, compiles Python syntax, packages tracked addon files, and verifies the ZIP. An explicit `release/connect-*` branch push invokes it and publishes a GitHub prerelease with a SHA-256 checksum. Local `dist` and `__pycache__` files are excluded from source manifests and packaging.
