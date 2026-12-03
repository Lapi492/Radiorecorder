This program records radio live streams (KBS 1FM by default, and any channel you add).
It works with ffmpeg (and Chrome/Chromedriver for KBS only).

You can choose the channel, set how long it will record, set a custom stream/page URL, and enable auto-upload to Google Drive.
(You have to enable Google Drive API and have your credentials to use auto-upload.)
Recordings are saved in `recordings/` next to the script, as `<channel>_<YYYYmmdd_HHMMSS>.mp3` (mono, 32kHz).
For further information, type `python record_radio.py --help`.

If you are using macOS, use caffeinate to prevent it from stop recording as system sleeping.
(For example: `caffeinate -i python3 record_radio.py --channel kbs1fm`)

##### Channels

```bash
python record_radio.py --list-channels
```

Channels are read from two files next to the script:

- `channels.json`: the shared list, committed to the repository (KBS 1FM).
- `channels.local.json`: your own channels. It is optional and listed in `.gitignore`, so it is never committed and `git pull` never touches it. An entry here with the same key as one in `channels.json` replaces it.

If the stream drops during recording, the recorder reconnects and keeps going until the requested duration is over (you may then get more than one file).

Examples:

```bash
python record_radio.py --channel kbs1fm --duration 7200 --upload # KBS 1FM, 2 h, upload to Drive
python record_radio.py --url https://example.com/live.m3u8 --name mystation --duration 600
```

`record_radio.py` replaces the old `record_kbs_1fm.py`. Running it with no options still records KBS 1FM for 2 hours, as before.

##### How to add a channel

1. Create `channels.local.json` next to `record_radio.py` (or open it if it exists).
2. Add an entry. The key (`mystation` below) is what you pass to `--channel`:

   ```json
   {
     "mystation": {
       "label": "My Station FM",
       "name": "my_station",
       "type": "direct",
       "urls": [
         "https://example.com/live/playlist.m3u8",
         "https://backup.example.com/live/playlist.m3u8"
       ]
     }
   }
   ```

   | Field | Required | Meaning |
   |---|---|---|
   | `type` | yes | `direct`: `urls` are stream URLs (HLS `.m3u8`, MP3/AAC streams) that ffmpeg can open. `kbs_page`: `urls` are KBS on-air web pages; the stream URL is read from the page with headless Chrome. |
   | `urls` | yes | One or more URLs, tried in order. If one fails, the next is used. |
   | `label` | no | Name shown by `--list-channels` (default: the key) |
   | `name` | no | Filename prefix for recordings, e.g. `my_station_20261203_074000.mp3` (default: the key) |

   To add more channels, add more entries inside the same `{ }`, separated by commas.
3. Check it: `python record_radio.py --list-channels` shows the new channel and which file it came from. A mistake in the file is reported with the file and channel name.
4. Test it: `python record_radio.py --channel mystation --duration 30`

To find a station's stream URL, open its live player in a browser, open the developer tools (Network tab), and look for a request ending in `.m3u8` while it plays. Stream URLs can change; if a channel stops working, check its URL first.

##### Installation

- Linux (deb)

  1. Install Python 3 and FFMPEG

  ```bash
  sudo apt install python3-dev python3-venv ffmpeg
  # KBS only: a Chrome/Chromium browser + driver
  sudo apt install chromium chromium-driver
  ```

  2. Create venv

  ```bash
  python3 -m venv venv
  source venv/bin/activate
  ```

  3. Install pip packages

  ```bash
  pip3 install --upgrade -r requirements.txt
  ```

