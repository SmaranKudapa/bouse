# bouse

Use your phone as a trackpad for your laptop, over Wi-Fi. No Bluetooth and no app to install: the phone just opens a webpage in Safari.

A small Python server runs on the laptop. It serves the trackpad page and listens on a WebSocket, and it moves the real cursor with [pynput](https://github.com/moses-palmer/pynput).

## Setup

You need Python 3.9 or newer on the laptop.

```bash
git clone https://github.com/SmaranKudapa/bouse
cd bouse
python -m venv .venv
# Windows:      .venv\Scripts\activate
# macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt
python server.py
```

The terminal prints an address, a 4-digit pairing code and a QR code:

```
  Open this on your phone:  http://192.168.1.42:8765
  Pairing code:             4821
```

**After the first time:** on Windows, just double-click **`start.bat`** in the bouse folder. It sets up the venv the first time and starts the server every time after. To have bouse start whenever you log in, press Win+R, type `shell:startup`, and put a shortcut to `start.bat` in that folder.

Scan the QR code with your iPhone camera and it pairs automatically. You can also type the address into Safari and enter the code. The phone and laptop have to be on the **same Wi-Fi network**.

**Tip:** In Safari, tap Share → **Add to Home Screen**. bouse then opens full-screen like an app, with its own icon.

### First run

- **Windows:** A firewall prompt appears the first time. Allow Python on **private networks**, or the phone can't reach it.
- **macOS:** Go to System Settings → Privacy & Security → **Accessibility** and turn on your terminal app (Terminal, iTerm, VS Code…). Without it, macOS won't let it move the cursor.

## Using it

The screen is a mouse seen from above. The **left and right buttons** are at the top, the **scroll wheel** sits between them, and the big area below is the **palm**.

| Do this | Get this |
|---|---|
| Press the left / right button | Left / right click (hold one to drag) |
| Drag the wheel up or down | Scroll, like rolling a real wheel |
| Tap the wheel | Middle click |
| Two-finger slide on the palm | Scroll |
| Pinch or spread on the palm | Zoom out / in (Ctrl + scroll on Windows, ⌘− / ⌘+ on a Mac) |
| Keyboard button | Type on the laptop, with esc, tab, arrows, ⌫ and ⏎ keys |

There are two ways to point, switched at the top of the screen:

- **Touch:** slide a finger on the palm like a trackpad. Tap to click, tap with two fingers to right-click, and tap then touch again and slide to drag.
- **Air:** point the phone at your screen and the gyroscope moves the cursor. Hold the phone flat like a remote or upright like a laser pointer; both work. By default it only aims while your thumb is on the palm, so you can lift it to reposition your hand. If a direction feels backwards, turn on "Flip left and right" or "Flip up and down" in settings.

Speeds, acceleration, natural scrolling and the rest are in the settings (the sliders icon). The phone remembers them.

### Setting up air mouse (once)

Safari only lets websites read the gyroscope over HTTPS. Safari also refuses secure WebSockets to self-signed certificates, so bouse makes its own small certificate authority, and your phone trusts it once:

1. Open bouse on your phone and tap **Air**. A setup sheet appears.
2. Tap **Download certificate**, then **Allow**.
3. Open Settings, tap **Profile Downloaded**, then **Install**.
4. Go to Settings → General → About → **Certificate Trust Settings** and turn on **bouse local CA**.
5. Back in bouse, tap **I've installed it**. It switches to the secure address (`https://…:8766`), and Safari asks for motion access. Tap **Allow**.

After that, the normal address switches to the secure one automatically. **Add bouse to your Home Screen from the secure address** so the icon opens straight into it.

The certificate authority can only vouch for private network addresses (192.168.x.x, 10.x.x.x and so on) and `.local` names. Even if someone copied it off your laptop, it couldn't be used to fake real websites on your phone. Its files are in `.bouse-certs/`. Delete that folder to start over, and remove the old profile from your phone in Settings → General → VPN & Device Management.

## Finding your laptop's local IP

The server prints it for you. To look it up yourself:

- **Windows:** Run `ipconfig` in a terminal. Under **Wireless LAN adapter Wi-Fi**, look for **IPv4 Address**, e.g. `192.168.1.42`. Or go to Settings → Network & internet → Wi-Fi → (your network) → **IPv4 address**.
- **macOS:** Run `ipconfig getifaddr en0`. Or go to System Settings → Wi-Fi → **Details…** next to your network → TCP/IP.
- **Linux:** Run `hostname -I`.

Local IPs usually start with `192.168.`, `10.` or `172.16–31.`. They can change when you reconnect to Wi-Fi, so check again if the phone stops finding the laptop.

## Options

```
python server.py --port 9000    # use a different port (HTTPS uses the next one, 9001)
python server.py --no-https     # skip HTTPS (no air mouse)
python server.py --new-code     # make a new pairing code (paired phones will need the new one)
python server.py --code 1234    # pick your own code
python server.py --dry-run -v   # log input instead of moving the mouse
```

The pairing code is saved in `.bouse-code`, so it stays the same between runs. If you get 5 wrong codes in a minute, that device is locked out for a minute.

## Troubleshooting

- **The phone can't connect.** Check that both devices are on the same network, and look at the firewall (above). Campus and hotel Wi-Fi (including eduroam) often block devices from talking to each other. If yours does, turn on your phone's **Personal Hotspot** and connect the laptop to it, then use the new IP the server prints.
- **The pointer moves but nothing clicks on macOS.** That's the Accessibility permission (above).
- **Horizontal scrolling doesn't work on Windows.** pynput only sends vertical wheel events on Windows.

## Security

The connection is plain HTTP on your local network and isn't encrypted. Anyone on the same network who has the pairing code can control the mouse. Use it on networks you trust, and run `--new-code` if someone else learns the code.
