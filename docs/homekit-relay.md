# HomeKit / Apple Home support (experimental relay)

## Why Apple Home showed "No Response"

`camera.<intercom>_camera` is a WebRTC-only entity: the browser is the WebRTC
peer and the integration only forwards signaling. It never overrode
`Camera.stream_source()`, so it returned `None`.

HomeKit Bridge does not use WebRTC. In Home Assistant Core 2026.11.3
(`homekit/type_cameras.py`, `Camera.start_stream`) it calls
`camera.async_get_stream_source()` and starts `ffmpeg -i <that url>`, sending
the output to Apple Home over SRTP. With no source it logs
`Camera has no stream source`, returns `False`, and pyhap follows with
`Failed to start/reconfigure stream, deleting session`.

Missing snapshots are a separate, secondary problem: HomeKit also asks
`camera.async_get_image()` for the tile preview, and since 0.5.2 server-side
snapshots are disabled on HA 2026.10+ because aiortc 1.15.0 cannot coexist
with PyAV 19. This change also fixes that, without aiortc.

Home Assistant Core does not need to change: HomeKit only needs a URL that
ffmpeg can read, and `stream_source()` is the supported extension point.

## The hardware constraint that shapes the design

The intercom digitizes one analog CVBS signal, so only one WebRTC session
carries picture; a second one receives black frames (README, issue #5). A
design that opens "one more session for HomeKit" would break whichever
consumer started second. All non-browser consumers must share one session.

## Architecture

```
                         one Ring session
 Ring <---WebRTC---- go2rtc (private instance, loopback) ---RTSP---> HomeKit's ffmpeg
                        ^  |  \                         \---JPEG--> snapshots
            WHEP POST   |  |   \--- RTSP ---> HA's go2rtc ---> listen-only browsers (opt-in)
                        |  v SDP answer
                   WhepServer (loopback, random token)
                        |
                 RingWebRtcStream  (same signaling code as the browser path)
```

* `stream_source()` returns `rtsp://127.0.0.1:<port>/intercom_<id>`.
* go2rtc is the binary Home Assistant already ships (core's `go2rtc`
  integration locates it with `shutil.which("go2rtc")`). The integration
  starts a **separate** instance and never touches the core-managed one.
  There is no new Python dependency and no add-on.
* go2rtc's `webrtc:` source (WHEP) POSTs a complete SDP offer to a tiny
  endpoint inside this integration. The endpoint forwards it to Ring with
  `RingWebRtcStream` and answers with Ring's SDP (plus any late ICE
  candidates). go2rtc then fans one producer out to any number of consumers.
* Everything listens on `127.0.0.1` only. The go2rtc API needs a random
  password, the WHEP URL a random token (both regenerated on every start).
  No router ports, no internet exposure, no change to Home Assistant's own
  HTTP server.
* When go2rtc has no consumers left for 10 s the Ring session is closed, so
  the capture path is released. A browser live view that starts while the
  relay is idle first closes it.
* go2rtc is supervised: it is restarted with back-off, streams are
  re-registered, and Ring sessions are released on every restart.
* If the `go2rtc` binary is missing the relay switches itself off and the
  integration behaves exactly like 0.5.4.

### Alternatives considered

| Option | Verdict |
|---|---|
| A. WebRTC to RTSP adapter | Chosen, using go2rtc (no aiortc/PyAV needed). |
| B. Native `stream_source()` only | Not enough alone: `stream_source()` must be readable by ffmpeg, and nothing in Python can speak WebRTC to Ring here (aiortc is blocked by av 19). The relay is what makes the URL real. |
| C. Change HomeKit Bridge in Core | Not needed. Also Core's `CLAUDE.md` and AI policy do not accept autonomous PRs. |
| D. Own streaming server | Equivalent to A but would add a dependency to write and maintain; go2rtc already ships with HA. |
| `ring:` source in go2rtc | Not usable: core's managed go2rtc disables that module, and a second client would also need the Ring refresh token, which rotates and could log Home Assistant out. |

## Behaviour with simultaneous consumers

| Open at the same time | Result |
|---|---|
| Apple Home + snapshots + `camera.record` | One shared Ring session. |
| Apple Home + HA browser, **listen-only** | Works only with `share_viewers: true`: the browser is served by Home Assistant's go2rtc from the same relay. |
| Apple Home + the Lovelace card **with microphone** | Not possible: the card must be Ring's direct peer to send audio. Whoever opens first keeps the picture; the other sees black. A warning is logged. |

With `share_viewers: false` (the default) every HA browser session is a direct
peer exactly as before, so Apple Home gets picture whenever HA is not showing
the camera.

## Configuration

```yaml
ring_intercom_camera:            # unchanged, still valid on its own
  homekit_relay: true            # default true. false = behave exactly like 0.5.4
  share_viewers: false           # default false. true = listen-only browsers join the relay
```

No change is needed in the HomeKit Bridge or in Apple Home.

## Install the experimental version

1. Back up: note your current version (HACS shows it) or copy
   `/config/custom_components/ring_intercom_camera/`.
2. HACS -> Ring Intercom Video Camera -> three dots -> **Redownload** ->
   enable "Show beta versions" and pick the `feat/homekit-relay` branch, or
   copy that branch's `custom_components/ring_intercom_camera/` folder over
   the old one.
3. Restart Home Assistant (a full restart; a reload is not enough).
4. Check the log for `go2rtc relay ready`. If you see "go2rtc binary not
   found", the relay is off and nothing else changed.

## Test in Apple Home

Automated tests cannot prove this part: it needs your Ring and an Apple device.

1. Make the intercom show picture (press the call button at the street
   panel, or the camera button on the indoor unit). The analog camera is only
   live then.
2. Close every HA view of the camera (dashboards, wallpanels, the card).
3. Open the camera tile in Apple Home. Expected: live video within a few
   seconds and the HomeKit tile no longer "No Response".
4. Enable debug logging for `custom_components.ring_intercom_camera` and
   `homeassistant.components.homekit.type_cameras`. Expected: no
   `Camera has no stream source`.
5. Leave the Home view. Within about 15 s the relay session should close
   (`binary_sensor.<name>_live_session` goes `off`).
6. Open the HA card with the microphone while Apple Home is closed: it must
   behave exactly as before.
7. Optional, with `share_viewers: true`: open the stock camera card (no mic)
   and Apple Home together.

If it fails, attach the log lines from `custom_components.ring_intercom_camera`
and `homekit.type_cameras` to the PR.

## Roll back

* Instant, no downgrade: set `homekit_relay: false` and restart. The
  integration then behaves like 0.5.4.
* Full: reinstall the previous version from HACS (or restore the folder you
  copied) and restart. Nothing is stored outside that folder; your HomeKit
  Bridge, entities and pairing are never modified.

## Known limitations

* Not verified against a physical Ring Intercom or Apple Home by the author
  of this change; see the test procedure above.
* Ring ICE negotiation from go2rtc (instead of a browser) has not been
  observed on real hardware. go2rtc uses its default STUN server.
* Two-way audio is untouched and out of scope; relay sessions are receive-only.
* One Ring session at a time is a hardware property and cannot be removed.
* The first frame takes as long as Ring needs to wake the device (about
  1-3 s) plus the HomeKit negotiation.
