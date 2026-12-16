<p align="center">
  <img src="static/icon-512.png" width="112" alt="bouse icon: a B shaped like a mouse">
</p>

<h1 align="center">bouse</h1>

<p align="center"><b>Turn your phone into a mouse with one QR code.</b></p>

<p align="center">No app to install on your phone. No Bluetooth. No account.</p>

---

## Three steps. That's it.

1. **[Download bouse.exe](https://github.com/SmaranKudapa/bouse/releases/latest/download/bouse.exe)** and double-click it.
2. **Scan the QR code** that pops up with your phone's camera.
3. **Your phone is a mouse.**

bouse then lives in your system tray and starts when you log in, so next time you just open the page on your phone. Add it to your Home Screen and it opens like an app.

## What your phone becomes

The whole screen is a mouse, drawn as three white boxes: **left and right buttons** on top with a **scroll wheel** between them, and the **palm** below. Tap the gear in the corner for everything else.

| | |
|---|---|
| **Touch** | Slide on the palm like a trackpad. Tap to click, two fingers to scroll, pinch to zoom. |
| **Air** | Point your phone at the screen and the cursor follows, using the gyroscope. |
| **Desk** | Lay the phone flat and slide it around like a real mouse. |
| **Keyboard** | A built-in keyboard that types on your laptop, with ctrl, alt and cmd/win shortcuts. |
| **Side wheel** | An optional tall scroll wheel down the edge of the screen. |
| **Light / dark** | White boxes on black bars, or the inverse. Light by default. |

## How it works

The phone page lives on the web at [bouse-sigma.vercel.app](https://bouse-sigma.vercel.app), so it's always secure (HTTPS), which is what lets Safari share the motion sensors. When you scan the QR code, your phone and laptop connect **directly to each other** over your Wi-Fi using WebRTC.

To set that connection up, the two sides swap one short "hello" message through [ntfy.sh](https://ntfy.sh), a free public relay. That message is encrypted with a key that only exists in your QR code, so the relay only ever sees scrambled text. After that, every tap and movement goes straight from your phone to your laptop, never through a server.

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
| `tray.py` | The tray app that `bouse.exe` runs |
| `.github/workflows/build.yml` | Builds `bouse.exe` and publishes it as the latest release on every push |
| `vercel.json` | Hosts `static/` as the web version |

## Security

- Your phone pairs by scanning the QR code, which holds a random 256-bit key. Without that key, nobody can connect to your laptop through the web version.
- The local address uses a 4-digit code, with a one-minute lockout after five wrong tries.
- The offline certificate authority can only vouch for private network addresses (192.168.x.x, 10.x.x.x, …) and `.local` names, so it can't be used to fake real websites.
- **Anyone with your QR code can control your mouse.** Don't post it. If it leaks, run `python server.py --new-key`, or delete `%APPDATA%\bouse\.bouse-cloud-key` and restart bouse.
