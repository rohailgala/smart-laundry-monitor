# Smart Laundry Monitor

An Arduino Uno monitors vibration on a shared washer and sends a Telegram alert when a load finishes. The washer remains marked as occupied until someone confirms the clothes have been collected.

## How it works

1. Press the monitor button before starting a wash. The sensor samples three axes at 50 Hz.
2. The firmware calculates vibration RMS each second and filters the readings with a five-second rolling median. It counts the 30 seconds of sustained motion needed to confirm a start toward the cycle duration.
3. Five minutes of quiet confirm completion. Ten seconds of sustained motion during that check cancel the countdown.
4. A Windows computer forwards readings over USB and an SSH tunnel to a Python service on Oracle Cloud. The service records the cycle in SQLite and queues the Telegram notification.

## Project files

| Folder | Contents |
| --- | --- |
| [Firmware](firmware/LaundryDetector/LaundryDetector.ino) | Arduino sketch for the sensor, LCD, LEDs, button and buzzer |
| [Hardware](hardware/Laundry-Hardware.pdf) | Wiring schematic and [component list](hardware/Components.csv) |
| [USB bridge](backend/spin-bridge) | Windows serial reader, SSH connection and tests |
| [Cloud service](backend/spin-service) | API, integrated web interface, Telegram worker, Docker configuration and tests |
| [Dashboard demo](dashboard) | Standalone interactive preview with simulated data |

Open `dashboard/index.html` in a browser to try the preview. It runs locally without hardware, accounts or phone alerts. The connected interface lives in `backend/spin-service/web`.

## Private configuration

The examples contain placeholders. Configure the service locally using `backend/spin-service/.env.example` as a template for `.env`. Use a unique session secret, a household password, a device token, a Telegram bot token and the destination chat ID.

Copy `backend/spin-bridge/bridge.example.json` to `backend/spin-bridge/private/bridge.json` locally. Use the same device token as the service. The SSH key root should contain a verified `known_hosts` file and a `keys-<Windows SID>/server.key` private key. Keep keys outside this repository.

Keep the service bound to loopback and use the SSH tunnel. Never commit populated configuration, keys, databases or recordings. The ignore rules apply to Git, not manual browser uploads.
