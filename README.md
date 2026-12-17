<p align="center">
  <img src="static/icon-512.png" width="120" alt="bouse logo: a mouse facing left, standing and leaning forward, with a tilted letter B floating behind its head as ears">
</p>

<p align="center">
  <img src="docs/hero.png" alt="bouse: a phone lying on a desk next to a laptop, moving its pointer">
</p>

<p align="center"><b>Turn your phone into a mouse with one QR code.</b><br>
No app to install on your phone. No Bluetooth. No account.</p>

---

## Three steps. That's it.

1. **[Download bouse](https://github.com/SmaranKudapa/bouse/releases/latest)** and open it.
   - **Windows:** `bouse-<version>.exe`. Double-click it.
   - **Mac:** `bouse-<version>-mac.dmg` (Apple silicon, M1 and newer) or `bouse-<version>-mac-intel.dmg` (older Intel Macs). Drag bouse into Applications and open it.
2. **Scan the QR code** that pops up with your phone's camera.
3. **Your phone is a mouse.** And a remote. And a trackpad. And a window to your screen.

bouse then lives in your system tray (the menu bar on a Mac) and starts when you log in, so next time you just open it on your phone. When there's a new version, the tray menu says so, and one click updates it. Add it to your Home Screen and it opens like an app.

### Put it on your Home Screen

In Safari, tap **Share → Add to Home Screen** for a full-screen bouse app. Add it after scanning and it's already paired. If it ever asks, tap **Scan the QR code here** and point your phone at your laptop's QR code; it stays paired from then on.

### How the phone finds your laptop

bouse runs a tiny relay of its own on Cloudflare's free plan (`relay/`). The phone and laptop meet there, then connect **directly**. If a network blocks direct connections (campus Wi-Fi, phone data), the mouse and keyboard go through the relay instead, so bouse works on any network (Live view needs a direct connection). Everything that passes through is encrypted with the key in your QR code; the relay can't read it.

### First time on a Mac

bouse isn't signed with a paid Apple developer certificate yet, so macOS asks a few things the first time:

1. **"Apple could not verify bouse…"** Click **Done**, then open **System Settings › Privacy & Security**, scroll down and click **Open Anyway**.
2. **Accessibility.** This lets bouse move the pointer and type. macOS asks right away; switch bouse on in the list it opens.
3. **Screen Recording.** This lets **Live view** show your windows. macOS asks the first time you open Live view.

If you skip one, the bouse menu shows a button to allow it later. bouse restarts itself once you switch a permission on, so it takes effect straight away.

---

## Desk: slide it like a real mouse

<img src="docs/desk.png" alt="A phone lying flat on a desk, sliding to the right, with arrows showing it moving left, right, forward and back">

Lay your phone face up and move it around. Left, right, forward and back all move the pointer, with no touching needed. Tap the two top boxes to click and drag the wheel to scroll, just like a real mouse.

It works like an optical mouse turned upside down: the front camera watches the ceiling slide past, which measures how far and how fast the phone moves. The pictures are compared on your phone and never leave it. In the dark, or under a completely plain ceiling, it switches to the motion sensors on its own (you can also pick **Motion** in settings). It even works if your case or camera bump makes the phone sit at a tilt.

## Air: it's a remote, too

<img src="docs/air.png" alt="A phone pointed at a big screen showing a slide, with a dotted line from the phone to the pointer">

Point your phone at the screen and the pointer follows. **Present slides from across the room, or control a laptop plugged into your TV from the couch.** Hold your thumb on the palm to aim and lift it to stop. **Recenter** snaps the pointer back to the middle of the screen, and **Steadiness** filters out hand shake.

## Touch: or just use it as a trackpad

<img src="docs/touch.png" alt="A phone used as a trackpad, moving the pointer on a laptop">

Slide to move, tap to click, two fingers to scroll, pinch to zoom.

## Live view: control your screen from your phone

<img src="docs/live.png" alt="A phone held sideways showing the laptop's screen live, with a tap on a chart">

Open **Live view** from the gear and your laptop’s screen streams to your phone, live. **Tap anywhere on it to click right there**, or use the **joystick and mini mouse** (left click, scroll wheel, right click) along the bottom, slide to point, hold to right-click, two fingers to scroll, and pinch to zoom in on small text. The keyboard works on top of it, and you can turn your phone sideways for a bigger picture. It's a remote desktop in your pocket.

## Everything else

<img src="docs/screens.png" alt="Four bouse screens: desk mode, air mode with the recenter button, the built-in keyboard, and settings with the response-time meter">

- **A real keyboard** that types on your laptop, with ctrl, alt and win/⌘ shortcuts, and esc, tab, del and the arrow keys. It's the button in the top-left corner.
- **A live response-time meter** in Settings, so you can see how fast your connection is.
- **One sensitivity slider** for every mode, plus scroll speed, scroll direction and an optional side scroll wheel.
- **Light or dark.** The look is white boxes on black bars, or the reverse.

## How it works

The phone page lives on the web at [bouse-sigma.vercel.app](https://bouse-sigma.vercel.app), so it's always secure (HTTPS), which is what lets Safari share the motion sensors. When you scan the QR code, your phone and laptop connect **directly to each other** over your Wi-Fi using WebRTC.

To set that connection up, the two sides swap one short "hello" message through bouse's own relay (a tiny Cloudflare Worker in `relay/`, with [ntfy.sh](https://ntfy.sh) as a backup). That message is encrypted with a key that only exists in your QR code, so the relay only ever sees scrambled text. After that, every tap and movement goes straight from your phone to your laptop. Only if a network blocks that does it go through the relay, still encrypted.

Everything is white boxes and black bars, animated, and set in [Instrument Sans](https://github.com/Instrument/instrument-sans).

## Good to know

- **Windows may warn you** the first time ("Windows protected your PC"), because bouse isn't code-signed. Click **More info → Run anyway**.
- **Allow it through the firewall** when Windows asks, on private networks, so your phone can reach it.
- **Desk mode** works out movement from the accelerometer, so it's rougher than a real mouse. Short, deliberate slides work best.
- **Campus or hotel Wi-Fi** sometimes blocks devices from talking to each other. If your phone can't connect, turn on your phone's hotspot and connect your laptop to it.
- **Lost the QR code?** Click the bouse icon in your tray and choose **Connect a phone…**.

---

## Run it from source (Mac, Linux, or Windows)

```bash
git clone https://github.com/SmaranKudapa/bouse
cd bouse
pip install -r requirements.txt
python server.py
```

On Windows you can also just double-click `start.bat`. On a Mac, give your terminal **Accessibility** permission (System Settings → Privacy & Security) so it can move the cursor. To run it in the tray instead, `pip install pystray pillow` and run `python tray.py`.

`server.py` prints the QR code right in the terminal. It also serves the page locally at `http://<your-laptop-ip>:8765` with a 4-digit code, for when there's no internet. Air and desk modes need HTTPS, and on the local address that means installing bouse's own certificate on your phone once. The page walks you through it.

```
python server.py --no-cloud    # local only, never touch the internet
python server.py --new-key     # new QR key (phones will need to re-scan)
python server.py --new-code    # new 4-digit code for the local address
python server.py --dry-run -v  # print input instead of moving the mouse
```

### Project layout

| File | What it is |
|---|---|
| `static/index.html` | The whole phone app, one file: mouse, modes, keyboard, settings |
| `server.py` | Runs on the laptop and moves the real cursor (pynput) |
| `cloud.py` | The direct phone-to-laptop connection (WebRTC) for the web version |
| `certs.py` | A tiny local certificate authority for the offline HTTPS mode |
| `tray.py` | The tray / menu-bar app that `bouse.exe` and `bouse.app` run |
| `macos.py` | Mac permissions (Accessibility, Screen Recording) and the menu-bar icon |
| `updates.py` | Checks for a new version and installs it |
| `.github/workflows/build.yml` | Builds `bouse.exe` and `bouse.app` (Apple silicon and Intel) and publishes them as the latest release on every push |
| `vercel.json` | Hosts `static/` as the web version |

## Security

- Your phone pairs by scanning the QR code, which holds a random 256-bit key. Without that key, nobody can connect to your laptop through the web version.
- The local address uses a 4-digit code, with a one-minute lockout after five wrong tries.
- The offline certificate authority can only vouch for private network addresses (192.168.x.x, 10.x.x.x, …) and `.local` names, so it can't be used to fake real websites.
- **Anyone with your QR code can control your mouse.** Don't post it. If it leaks, run `python server.py --new-key`, or delete `.bouse-cloud-key` from bouse's folder (`%APPDATA%\bouse` on Windows, `~/Library/Application Support/bouse` on a Mac) and restart bouse.
