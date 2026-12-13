# 📞 Ring Intercom Video Camera

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![License](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![GitHub release](https://img.shields.io/github/v/release/cmos486/ring-intercom-video)](https://github.com/cmos486/ring-intercom-video/releases)

> 🏠 Home Assistant custom integration that adds a **WebRTC live-stream camera** for the **Ring Intercom Handset Video** (2024/2025 model with built-in camera).

The official Ring integration only exposes an *Open door* button and ding entities for intercoms. This component adds the missing **camera entity with native WebRTC live view** — the same streaming technology Ring uses for its doorbell cameras.

---

## 🧩 The full picture: backend + frontend

This repository is the **backend integration**. There is a companion **Lovelace card** that pairs with it to give you the full intercom experience (video, two‑way audio, open door, hang up) from any HA dashboard.

| Piece | Repo | What it does |
|---|---|---|
| 🛰️ **Integration (this repo)** | [`ring-intercom-video`](https://github.com/cmos486/ring-intercom-video) | Creates the `camera.*` entity and bridges WebRTC signaling between HA and Ring |
| 🎛️ **Lovelace card** | [`ring-intercom-video-card`](https://github.com/cmos486/ring-intercom-video-card) | UI with two‑way audio, pick‑up / hang‑up and open‑door buttons |

You can use this integration on its own (you'll get a working camera entity), but the card is what turns it into a real intercom on your dashboards or wallpanels.

---

## ✨ Why?

The Ring Intercom Video replaces analog intercoms (e.g. Fermax, Tegui, Comelit) and includes a camera that digitizes the analog CVBS video signal. However:

- ❌ The official HA Ring integration doesn't create camera entities for intercoms
- ❌ Standard Ring snapshot/recording APIs don't work for this device (they require Ring Protect)
- ✅ The device **does** support WebRTC live view, using the exact same protocol as Ring doorbells

This component bridges that gap.

---

## 🛠️ How it works

```
Lovelace (browser)  <-->  Camera Entity  <-->  Ring Signaling  <-->  Ring Intercom
   [WebRTC peer]         [SDP/ICE bridge]      [WebSocket]          [720x576 H.264]
```

1. 🖥️ You open the camera card in your dashboard
2. 🌐 Your browser creates a WebRTC connection (SDP offer)
3. 🔀 This component forwards it to Ring's signaling server via `python-ring-doorbell`
4. 📨 Ring returns the SDP answer and ICE candidates
5. 🎥 Your browser connects directly to the Ring device — live video at ~25fps

> ⚡ **No server‑side video processing.** No `aiortc`, no `ffmpeg`, no `Pillow` for the live stream. The browser handles all the WebRTC decoding natively.

---

## 🎛️ Companion Lovelace card

For a full intercom experience, install the companion card:

👉 **[ring-intercom-video-card](https://github.com/cmos486/ring-intercom-video-card)**

What the card adds on top of this integration:

- 📹 **Live video** in any Lovelace dashboard
- 🎤 **Two‑way audio** with a push‑to‑talk button (uses your browser's microphone)
- 📞 **Pick up / Hang up** buttons (clean WebRTC session teardown — releases mic and camera)
- 🔓 **Open door** button (presses the Ring integration's `button.*` opener, a ring-mqtt `lock.*`, or any custom service of your choice)
- 🪟 **Pop‑up on a wallpanel** — pairs nicely with [`browser_mod`](https://github.com/thomasloven/hass-browser_mod) so a ding can automatically open the card as a popup on your tablet / wallpanel
- 🌍 **Multi‑language UI** (Spanish, English, Catalan) with auto‑detection
- 🛠️ **Visual editor** — pick entities, no YAML needed

> 💡 **Suggested setup:** integration + card + `browser_mod` automation triggered on `event.<intercom>_ding` → instant doorphone on every wallpanel in the house.

---

## 🔌 Device compatibility

| Device | Kind | Supported |
|--------|------|-----------|
| Ring Intercom Handset Video (2024/2025) | `intercom_handset_video` | ✅ Yes |
| Ring Intercom (audio only) | `intercom_handset_audio` | ❌ No (no camera) |

Tested with Fermax 3304/99139 (5‑wire) as the predecessor analog intercom.

---

## ⚠️ Important: camera behavior

The analog intercom camera (Fermax CVBS) only outputs video when activated:

- 🛎️ **During a ding** — someone presses the call button on the street panel
- 🖐️ **Manual activation** — pressing the camera button on the indoor handset

When the camera is not active, the stream shows a **black image**. This is normal — it's how analog intercoms work.

> 💡 **Tip:** If you have a Zigbee/Z‑Wave relay connected to the camera button on your indoor unit, you can trigger the camera via HA automation before opening the stream.

### 🔒 One consumer at a time

The intercom digitizes a **single** analog CVBS signal, so only one WebRTC session can actually carry
picture. A second concurrent session negotiates fine and receives H.264 — with black frames.

That has one visible consequence: **while you have a live view open, snapshots serve the last cached image
instead of capturing a new one.** Capturing would open a competing session and return black, replacing a
good image with a useless one. This is the hardware being honest, not a limitation of the integration.

Note this hits the ordinary path: opening the camera's more‑info dialog starts a live preview, so a
snapshot taken from that same dialog is exactly the colliding case. To capture a fresh still, call
`camera.snapshot` with no client viewing the camera — including wallpanels, which hold a session open for
as long as the card is displayed.

If there is **no** cached image yet — a live view is open and Home Assistant has just restarted —
`camera.snapshot` fails with *"Unable to get image"* rather than returning anything. That's deliberate: the
only image it could produce in that moment is a black one, and an error is more honest than a picture that
looks like a broken camera.

To see whether anything is streaming, use the `binary_sensor.<device_name>_live_session` entity described
below.

---

## 📥 Installation

### 🟢 HACS (recommended)

1. Open **HACS** in Home Assistant
2. Go to **Integrations** → click the **⋮ menu** (top right) → **Custom repositories**
3. Add this URL: `https://github.com/cmos486/ring-intercom-video`
4. Category: **Integration**
5. Click **Add**, then search for *"Ring Intercom Video Camera"* and download it
6. **Restart** Home Assistant

### 🔧 Manual

1. Copy the `custom_components/ring_intercom_camera/` folder to your HA `custom_components/` directory
2. **Restart** Home Assistant

---

## ⚙️ Configuration

Add to your `configuration.yaml`:

```yaml
ring_intercom_camera:
```

Restart Home Assistant. The component will **auto‑discover** `intercom_handset_video` devices from your existing Ring integration.

Two entities will appear 🎉

| Entity | What it's for |
|---|---|
| `camera.<device_name>_camera` | Live WebRTC view and snapshots |
| `binary_sensor.<device_name>_live_session` | `on` while at least one browser holds a live view. Its `session_count` attribute gives the exact number |

The binary sensor exists because of the one‑consumer constraint above: use it to keep automations from
competing with someone who is using the intercom, and to spot a stuck session count (which would keep
snapshots pinned to the cache). Bear in mind that a wallpanel permanently displaying the card keeps it
`on` indefinitely, so an automation that waits for idle would never run.

### 📸 Example: snapshot to your phone on every ding

Notify your phone when someone rings, give the camera a moment to wake up, and — only if nobody has
already picked up — send a snapshot. The `live_session` check keeps the snapshot from colliding with
someone who's answering (see *One consumer at a time*).

```yaml
automation:
  - alias: "Intercom: snapshot on ding"
    triggers:
      - trigger: state
        entity_id: event.front_entrance_ding
        not_from: unavailable
    actions:
      - action: notify.mobile_app_your_phone
        data:
          message: "Someone is at the door"
      - delay: "00:00:02"
      - condition: state
        entity_id: binary_sensor.front_entrance_live_session
        state: "off"
      - action: camera.snapshot
        target:
          entity_id: camera.front_entrance_camera
        data:
          filename: /config/www/intercom/last_ding.jpg
      - action: telegram_bot.send_photo
        data:
          file: /config/www/intercom/last_ding.jpg
          caption: "Front entrance"
```

Replace the entity IDs with your own, and swap the last step for whatever notifier you use.
`camera.snapshot` needs the target directory to be in `allowlist_external_dirs`.

---

## 📋 Prerequisites

- ✅ The official **[Ring](https://www.home-assistant.io/integrations/ring/)** integration must be configured and working in HA
- ✅ Your Ring account must have an **Intercom Handset Video** device
- ✅ HACS installed (for HACS installation method)

---

## 🔐 Authentication

> **You don't need to configure any credentials.** This component reuses the authentication from the official Ring integration already set up in your Home Assistant.

Under the hood:

- 🔑 The official Ring integration handles all login / OAuth / 2FA via its config flow (Settings → Integrations → Ring)
- 🔗 This component declares `ring` as a dependency and accesses the already‑authenticated Ring API client from `hass.data["ring"]`
- 🚫 No tokens, passwords, or API keys are stored or managed by this component

If your Ring integration is working (you can see your intercom's *Open door* button and ding entities), this component will work too — no extra login needed.

---

## 🎨 Dashboard setup

You have two options:

- 🎛️ **Use the companion [Ring Intercom Video Card](https://github.com/cmos486/ring-intercom-video-card)** *(recommended)* — full intercom UX with video + two‑way audio + open door + hang up.
- 📷 **Use a built‑in card** — any Picture Entity or Camera card. When you click the live view button, WebRTC streaming starts automatically. Two‑way audio is available through Home Assistant's own camera dialog, see *Native two‑way audio* below.

### 🎙️ Native two‑way audio (Home Assistant Labs)

The camera entity declares Home Assistant's `two_way_audio` camera capability. Newer Home Assistant versions use it to show a **Start talking** button in the camera's more‑info dialog, with no custom card involved.

Requirements:

- A Home Assistant version that has the two‑way audio preview feature (it ships with the camera integration; look for **Two‑way audio** under *Settings → System → Labs*). On older versions this integration works exactly as before.
- The **Two‑way audio** Labs feature turned on.

Home Assistant decides how the microphone reaches the camera, not this integration:

- Over **HTTPS** the browser (or the app) opens the microphone itself.
- Over plain **HTTP** browsers block the microphone. Home Assistant's frontend can instead ask the official mobile app to stream the microphone in a separate WebRTC session, but only for app versions that implement it. Check Home Assistant's own Labs description and the app's release notes for the current status; this integration cannot change it.

> ⚠️ Native two‑way audio opens its extra WebRTC session through this entity just like the live view does. The intercom has a single capture path (see *One consumer at a time*), so if talking with the app's separate microphone session disturbs the picture on your device, please open an issue with the debug log.

---

## 🧪 Technical details

This component:

1. 🐒 **Monkey‑patches `RingOther`** (the intercom class in `python-ring-doorbell`) to add WebRTC streaming methods — the same methods that `RingDoorBell` has for doorbell cameras
2. 🎥 **Creates a camera entity** with `CameraEntityFeature.STREAM` that implements the HA WebRTC signaling interface (`async_handle_async_webrtc_offer`, `async_on_webrtc_candidate`, `close_webrtc_session`)
3. 🛰️ Uses `python-ring-doorbell`'s `RingWebRtcStream` for all signaling — no custom WebSocket/HTTP code needed

---

## 🔧 Troubleshooting

**❓ No camera entity appears after restart**
- Check that the official Ring integration is working (Settings → Integrations → Ring)
- Verify your device is an `intercom_handset_video` (not `intercom_handset_audio`)
- Check HA logs for `ring_intercom_camera` entries

**❓ "Setup failed" / integration won't load after updating to Home Assistant 2026.10**
- Versions up to 0.5.1 declared `aiortc` as a requirement, and aiortc 1.15.0 can't coexist with the PyAV
  version in HA 2026.10, so HA refused to load the whole integration. Update to 0.5.2 or later
- 0.5.2–0.5.4 dropped `aiortc` to stay loadable, so snapshots were unavailable on HA 2026.10+. 0.5.5
  requires `aiortc>=1.16.0`, which supports HA's PyAV 19, and snapshots work again
- The error is logged by `homeassistant.setup` / `homeassistant.requirements` ("Requirements for
  ring_intercom_camera not found"), not under this component's logger — so filtering the logs by
  `ring_intercom_camera` hides it

**❓ No ding events in HA (and no notifications in the Ring app either)**
- Dings come from the official Ring integration, which only receives what Ring's cloud sends. If the
  Ring app itself isn't notifying you, HA can't either — this integration can't work around it
- One user fixed this by contacting Ring support, who pushed an update to the intercom. Reinstalling the
  app, logging out everywhere or rewiring the device didn't help

**❓ The Ring app notifies you, but HA's `event.<device>_ding` never updates (since October 2026)**
- Look for `binascii.Error: Incorrect padding` / `shutting down FcmPushClient` in the full HA log. Ring
  changed the format of its push encryption headers and the `firebase-messaging` library used by the
  official Ring integration can't parse them, so its listener stops at the first ding
- Tracked in [home-assistant/core#191852](https://github.com/home-assistant/core/issues/191852); this
  integration relies on the official one for dings and can't fix it on its own

**❓ Live view shows black / no video**
- This is expected when the Fermax camera is not active
- The analog camera only outputs video during a ding or manual activation
- Try pressing the call button on the street panel, then open the live view

**❓ Snapshots come out all black**
- If the camera isn't active, that's the expected case above — activate it first (ding or handset button)
- If the camera *is* active and you can see video: something is holding a live view open, and the snapshot
  is serving its cache rather than capturing black. Check `binary_sensor.<device_name>_live_session`, close
  every client showing the camera (**including wallpanels**), and call `camera.snapshot` from
  Developer Tools → Actions with a `filename:` so no preview is opened
- If it's still black with nothing streaming, enable debug logging (see below): the capture logs how many
  frames it examined and the best brightness it saw, which distinguishes "no signal arrived" from
  "the capture window was too short"

**❓ `camera.snapshot` fails with "Unable to get image"**
- Expected if a live view is open and there's no cached image yet, e.g. right after a restart. See
  *One consumer at a time* above — close the live view and try again

**❓ Live view button doesn't appear**
- Make sure you're using a browser that supports WebRTC (Chrome, Firefox, Safari, Edge — all current versions)
- Check that `CameraEntityFeature.STREAM` is listed in the entity attributes

**❓ No "Start talking" button in the camera dialog**
- Turn on **Two‑way audio** in *Settings → System → Labs* and reload the page
- Make sure you run this integration version or newer and restart Home Assistant after updating
- The button only appears for cameras that stream over WebRTC, which this entity always does

**❓ Two‑way audio doesn't work / microphone is silent**
- The browser requires a **secure context** (HTTPS) to access the microphone, unless Home Assistant can delegate the microphone to the mobile app (see *Native two‑way audio*)
- Use Nabu Casa, a reverse proxy with Let's Encrypt, or a native HA HTTPS certificate
- Also make sure you're using the [companion card](https://github.com/cmos486/ring-intercom-video-card) — built‑in HA camera cards do not implement two‑way audio

**❓ Ring Protect subscription**
- **Not required.** This component uses WebRTC live view which works without any subscription
- Snapshots and recordings stored in the cloud do require Ring Protect, but this component doesn't use those APIs

**❓ Connection takes a few seconds / audio feels laggy**
- Most of the live‑stream latency (audio delay, time to connect) comes from Ring's cloud relay and the intercom's own audio buffering — the media flows **directly browser ↔ Ring**, not through this component, so there's little it can change.
- To find out *where* the connection‑setup seconds actually go, enable debug logging for this component. It's **opt‑in** and silent for everyone else. Enable it at runtime (no restart) from **Developer Tools → Actions**:

  ```yaml
  action: logger.set_level
  data:
    custom_components.ring_intercom_camera: debug
  ```

  …or persistently in `configuration.yaml`:

  ```yaml
  logger:
    logs:
      custom_components.ring_intercom_camera: debug
  ```

  Then pick up a call and check the log. You'll see timestamps for each phase:

  ```
  WebRTC <id>: offer received, contacting Ring
  WebRTC <id>: Ring answer received after 850ms
  WebRTC <id>: first Ring ICE candidate after 920ms
  ```

  A high "Ring answer received" time means Ring is the bottleneck (device wake‑up + cloud); a fast answer but slow video usually points to ICE negotiation on the browser/card side.

---

## 🙏 Attribution

This integration builds on top of:

- 📚 **[python-ring-doorbell](https://github.com/python-ring-doorbell/python-ring-doorbell)** (LGPL‑3.0) — Python library for Ring devices. This component monkey‑patches its `RingOther` class at runtime to add WebRTC stream support for intercom devices.
- 🏠 **[Home Assistant Ring Integration](https://github.com/home-assistant/core/tree/dev/homeassistant/components/ring)** (Apache 2.0) — The camera entity's WebRTC signaling interface is modeled after the official Ring camera implementation in HA Core.

---

## 📄 License

[Apache License 2.0](LICENSE)

Copyright 2026 Kilian Ubeda Cano
