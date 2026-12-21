# 📞 Ring Intercom Video Camera

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![License](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![GitHub release](https://img.shields.io/github/v/release/cmos486/ring-intercom-video)](https://github.com/cmos486/ring-intercom-video/releases)

> 🏠 Home Assistant custom integration that adds a **WebRTC live-stream camera** for the **Ring Intercom Handset Video** (2024/2025 model with built-in camera).

The official Ring integration only exposes lock and ding entities for intercoms. This component adds the missing **camera entity with native WebRTC live view** — the same streaming technology Ring uses for its doorbell cameras.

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
- 🔓 **Open door** button (calls `lock.unlock` or any custom service of your choice)
- 🪟 **Pop‑up on a wallpanel** — pairs nicely with [`browser_mod`](https://github.com/thomasloven/hass-browser_mod) so a ding can automatically open the card as a popup on your tablet / wallpanel
- 🌍 **Multi‑language UI** (Spanish, English, Catalan) with auto‑detection
- 🛠️ **Visual editor** — pick entities, no YAML needed

> 💡 **Suggested setup:** integration + card + `browser_mod` automation triggered on `binary_sensor.<intercom>_ding` → instant doorphone on every wallpanel in the house.

---

## 🔌 Device compatibility

| Device | Kind | Supported |
|--------|------|-----------|
| Ring Intercom Handset Video (2024/2025) | `intercom_handset_video` | ✅ Yes |
| Ring Intercom (audio only) | `intercom_handset_audio` | 🧪 Experimental — two‑way audio only |

Tested with Fermax 3304/99139 (5‑wire) as the predecessor analog intercom.

### 🧪 Audio-only intercoms (`intercom_handset_audio`)

This branch adds support for the audio-only Ring Intercom, which has **no camera**. Ring's WebRTC live
view accepts an audio-only session on this hardware and the uplink reaches the outdoor speaker, so you
get working **two-way audio** — confirmed on real hardware (Comelit / Simplebus2 chain).

What is different from the video model:

- 📷 **No snapshots.** `camera.snapshot` and entity pictures return nothing; there is no video track to
  grab. The server-side aiortc path is disabled for this kind, so nothing is attempted.
- 🎛️ **The card must offer audio only** — no `recvonly` video transceiver. Ring mirrors every offered
  m-line into its answer, so asking for video on a camera-less device just yields a permanently black
  `<video>`. The entity exposes `audio_only: true` in its attributes for exactly this.
- 🗣️ **Speak continuously when testing.** Something in the Ring → building-intercom chain is
  voice-switched: a pulsed test tone gets discarded and looks like a total failure. Browser audio is
  continuous by construction, so this only bites synthetic test rigs.

---

## ⚠️ Important: camera behavior

The analog intercom camera (Fermax CVBS) only outputs video when activated:

- 🛎️ **During a ding** — someone presses the call button on the street panel
- 🖐️ **Manual activation** — pressing the camera button on the indoor handset

When the camera is not active, the stream shows a **black image**. This is normal — it's how analog intercoms work.

> 💡 **Tip:** If you have a Zigbee/Z‑Wave relay connected to the camera button on your indoor unit, you can trigger the camera via HA automation before opening the stream.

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

Restart Home Assistant. The component will **auto‑discover** `intercom_handset_video` and `intercom_handset_audio` devices from your existing Ring integration.

A new camera entity will appear: `camera.<device_name>_camera` 🎉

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

If your Ring integration is working (you can see your intercom's lock and ding entities), this component will work too — no extra login needed.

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
- Verify your device is an `intercom_handset_video` or `intercom_handset_audio`
- Check HA logs for `ring_intercom_camera` entries — it logs the kind it discovered

**❓ Live view shows black / no video**
- On `intercom_handset_audio` this is permanent and expected: the device has no camera. Audio is the
  only media; use the companion card, which hides the video element when `audio_only` is set.
- This is expected when the Fermax camera is not active
- The analog camera only outputs video during a ding or manual activation
- Try pressing the call button on the street panel, then open the live view

**Dark or black snapshots on Intercom Video**

Server-side snapshots require an importable, compatible `aiortc` (not installed by this beta).
Audio-only intercoms skip capture entirely. On video models, activate the camera with
a call or the handset button. At night, the analog camera can take several seconds
to adjust its gain. Capture looks for 10 consecutive non-flat picture frames
whose mean brightness varies by at most 3% of the maximum. Dark scenes (window
maximum below 30) also need a second of continuous picture before settling.
Otherwise the brightest picture seen is used. If only idle frames arrive, the
brightest with mean luma at least 5 can be returned.

The six seconds start when capture begins, including imports, ticket and connection
setup. Slow setup can leave little or no time for frames. Setup has its own timeouts,
so total time can exceed six seconds. Signaling stops waiting for new messages one
second after the frame deadline at the latest.

With debug logging enabled, check the frame count, stop reason (`plateau`, `deadline`,
`error` or `cap`), first picture frame and best mean luma. A first picture frame of
0 means no picture was detected. Best luma is the peak, not necessarily the saved
frame. If the session ends before the frame loop finishes, look for the setup or
signaling failure, exhausted budget during setup or signaling, or missing-track/early-close message. An
unavailable dependency or failed ticket request is logged before peer setup.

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
