# Phone relay

The S21 sits between the camera and the server. It has two jobs: pull frames off the T7, then push them to the PC.

## Recommended v0: USB OTG plus folder sync

1. Cable: the T7 uses a Mini-B USB port. Verify the port on your body before buying anything. Use a USB-C to Mini-B OTG cable, or a USB-C OTG adapter plus the cable that came with the camera. The S21 is the USB host. The camera runs on its own battery.
2. Set the camera connection to PTP. On the T7 this is under the communication settings. Do not mount it as a mass storage device.
3. Install a Canon PTP app on the S21. DSLR Controller is the long-running option. It captures and downloads frames to a folder on the phone. Confirm the auto-download setting before a shoot.
4. Install Syncthing on the S21 and the PC. Share the download folder from the phone to `%LOCALAPPDATA%\PhotoPipeline\storage` on Windows or `${XDG_DATA_HOME:-$HOME/.local/share}/photo-pipeline/storage` on macOS and Linux. Disable battery optimization for Syncthing and allow background data.
5. The server sees new files on its next refresh. No custom code on the phone.

Why USB: T7 Wi-Fi mode often makes the camera an access point, which takes the phone off the LAN. USB OTG leaves Wi-Fi free for the upload to the PC.

Caveats:

- Confirm the T7 port type before buying a cable.
- USB OTG and charging at the same time needs a powered hub.
- Android may kill background sync. Check after a 20 minute idle.
- Syncthing can expose a file before the copy finishes. The server may score a partial file. If that happens, sync to a staging folder and move on rename, or use `/upload` from a custom client.

## Option B: Canon Camera Connect over Wi-Fi

Official app. Good for remote shooting and manual transfer. It does not push to a custom server. Use it to validate the camera link, not as the pipeline.

## Option C: custom Android app

Build this if third-party apps are not acceptable.

- USB host permission and a PTP session. Canon uses PTP with vendor extensions. libgphoto2 through the NDK is the practical route.
- Download objects from the camera to app storage.
- Foreground service plus a persistent upload queue.
- `POST /upload` with multipart field `file`. Add `X-Pipeline-Token` when the server sets `PIPELINE_TOKEN`.
- Retry on network loss and keep the local copy until the server returns 2xx.
- Show a persistent notification with queue depth and last error.

This is the largest piece of work in the project. The first two options get a working pipeline sooner.

## Check the link

On the S21 browser, open `http://<pc-lan-ip>:8787/health`. If it does not answer, check the Windows firewall rule for port 8787 and confirm both devices are on the same network.
