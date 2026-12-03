"""Record radio live streams with ffmpeg. Channels are defined in channels.json
(shared) and channels.local.json (personal, not committed).

Usage examples:
    python record_radio.py --list-channels
    python record_radio.py --channel kbs1fm --duration 7200 --upload
"""
import argparse
import json
import os
import pickle
import shutil
import subprocess
import sys
import time
from datetime import datetime

# All paths are relative to this script, so it works from cron regardless of cwd.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RECORDINGS_DIR = os.path.join(BASE_DIR, "recordings")
CREDENTIALS_FILE = os.path.join(BASE_DIR, "credentials.json")
TOKEN_FILE = os.path.join(BASE_DIR, "token.pickle")

# If modifying these scopes, delete the file token.pickle.
SCOPES = ['https://www.googleapis.com/auth/drive.file']

# Channel lists. channels.local.json is optional and not committed; its entries are
# added to channels.json, and an entry with the same key replaces the shared one.
CHANNEL_FILES = [
    os.path.join(BASE_DIR, "channels.json"),
    os.path.join(BASE_DIR, "channels.local.json"),
]
CHANNEL_TYPES = ("direct", "kbs_page")
DEFAULT_CHANNEL = "kbs1fm"

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"


def log(msg):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


# -------------------------------------------------------------------- channels

def load_channels():
    """Reads the channel files. Returns {key: channel dict}; each channel also gets
    'source' (the file it came from). Raises ValueError on a malformed file."""
    channels = {}
    for path in CHANNEL_FILES:
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            raise ValueError(f"{os.path.basename(path)}: invalid JSON ({e})")
        if not isinstance(data, dict):
            raise ValueError(f"{os.path.basename(path)}: must be a JSON object of channels")
        for key, ch in data.items():
            where = f"{os.path.basename(path)}, channel '{key}'"
            if not isinstance(ch, dict):
                raise ValueError(f"{where}: must be an object")
            if ch.get("type") not in CHANNEL_TYPES:
                raise ValueError(f"{where}: 'type' must be one of {', '.join(CHANNEL_TYPES)}")
            urls = ch.get("urls")
            if not isinstance(urls, list) or not urls or not all(isinstance(u, str) for u in urls):
                raise ValueError(f"{where}: 'urls' must be a non-empty list of strings")
            channels[key] = {
                "name": ch.get("name") or key,
                "label": ch.get("label") or key,
                "type": ch["type"],
                "urls": urls,
                "source": os.path.basename(path),
            }
    return channels


# ---------------------------------------------------------------- Google Drive

def get_google_drive_service(interactive=False):
    """Gets Google Drive service with proper authentication."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    creds = None
    # token.pickle stores the user's access and refresh tokens, and is
    # created automatically when the authorization flow completes for the first time.
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, 'rb') as token:
            creds = pickle.load(token)
    # If there are no (valid) credentials available, let the user log in.
    if creds and not creds.valid and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as e:
            log(f"Could not refresh Google token ({e}); a new login is needed.")
            creds = None
    if not creds or not creds.valid:
        if not interactive and not sys.stdin.isatty():
            # Running from cron: nobody can complete a browser login, so fail instead of hanging.
            raise RuntimeError("Google Drive login required. Run `python record_radio.py --auth` "
                               "in a terminal, then try again.")
        flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
        creds = flow.run_local_server(port=0)
        # Save the credentials for the next run
        with open(TOKEN_FILE, 'wb') as token:
            pickle.dump(creds, token)

    return build('drive', 'v3', credentials=creds)


def upload_to_drive(file_path, folder_id=None):
    """Uploads a file to Google Drive. Returns the file ID, or None on failure."""
    from googleapiclient.http import MediaFileUpload
    try:
        service = get_google_drive_service()
        file_metadata = {'name': os.path.basename(file_path)}
        if folder_id:
            file_metadata['parents'] = [folder_id]

        media = MediaFileUpload(file_path, mimetype='audio/mpeg', resumable=True)
        file = service.files().create(
            body=file_metadata,
            media_body=media,
            fields='id'
        ).execute()

        log(f"File uploaded successfully. File ID: {file.get('id')}")
        return file.get('id')
    except Exception as e:
        log(f"An error occurred while uploading to Google Drive: {e}")
        return None


def delete_local_file(file_path):
    """Deletes a local file. Returns True on success."""
    try:
        os.remove(file_path)
        log(f"Successfully deleted local file: {file_path}")
        return True
    except Exception as e:
        log(f"Error deleting local file {file_path}: {e}")
        return False


# ------------------------------------------------------------ stream resolving

def resolve_kbs_stream(page_url):
    """Opens a KBS on-air page in headless Chrome and returns the JWPlayer stream URL."""
    # Imported lazily so channels that don't need a browser don't need Selenium/Chrome.
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.support.ui import WebDriverWait

    options = Options()
    options.add_argument("--headless")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-gpu")
    options.add_argument("--disable-dev-shm-usage")

    driver = webdriver.Chrome(options=options)
    try:
        log(f"Navigating to: {page_url}")
        driver.get(page_url)
        log("Waiting for stream to load...")
        WebDriverWait(driver, 15).until(
            lambda d: d.execute_script(
                "return typeof jwplayer === 'function' && jwplayer('kbs-social-player').getPlaylistItem() != null")
        )
        return driver.execute_script("return jwplayer('kbs-social-player').getPlaylistItem().file;")
    finally:
        driver.quit()


def candidate_streams(source_type, urls):
    """Yields stream URLs to try, in order."""
    for url in urls:
        if source_type == "direct":
            # ffmpeg itself fails fast on an unreachable URL, then the next one is tried.
            yield url
        elif source_type == "kbs_page":
            try:
                yield resolve_kbs_stream(url)
            except Exception as e:
                log(f"  failed to get stream from {url}: {e}")
        else:
            raise ValueError(f"Unknown source type: {source_type}")


# ------------------------------------------------------------------- recording

def find_ffmpeg(ffmpeg_arg):
    if os.path.isabs(ffmpeg_arg) or os.path.sep in ffmpeg_arg:
        return os.path.abspath(os.path.expanduser(ffmpeg_arg))
    path = shutil.which(ffmpeg_arg)
    if path is None:
        raise FileNotFoundError(f"ffmpeg executable '{ffmpeg_arg}' not found in PATH")
    return path


def record_stream(ffmpeg_bin, stream_url, output_file, seconds):
    """Records audio from stream_url into output_file. Returns ffmpeg's exit code."""
    cmd = [
        ffmpeg_bin,
        "-loglevel", "warning",
        "-user_agent", USER_AGENT,
        "-reconnect", "1",
        "-reconnect_streamed", "1",
        "-reconnect_delay_max", "10",
        "-i", stream_url,
        "-map", "0:a:0",     # first audio track only
        "-vn",               # drop video (some radio streams also carry a video track)
        "-ac", "1",          # mono
        "-ar", "32000",      # 32kHz sample rate
        "-c:a", "libmp3lame",
        "-q:a", "4",
        "-t", str(int(seconds)),
        output_file,
    ]
    return subprocess.run(cmd).returncode


def new_output_path(name):
    """recordings/<name>_<YYYYmmdd_HHMMSS>.mp3, with a suffix if that name is taken."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(RECORDINGS_DIR, f"{name}_{stamp}.mp3")
    n = 1
    while os.path.exists(path):
        path = os.path.join(RECORDINGS_DIR, f"{name}_{stamp}_{n}.mp3")
        n += 1
    return path


def media_duration(ffmpeg_bin, path):
    """Returns the duration of a media file in seconds using ffprobe (0 if unknown)."""
    ffprobe = os.path.join(os.path.dirname(ffmpeg_bin), "ffprobe")
    if not os.path.exists(ffprobe):
        ffprobe = shutil.which("ffprobe") or "ffprobe"
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=30).stdout.strip()
        return float(out)
    except Exception:
        return 0.0


def record(source_type, urls, name, duration, ffmpeg_bin):
    """Records for `duration` seconds, failing over between URLs and retrying until time runs out.
    Returns a list of recorded files (more than one if the stream dropped and was restarted)."""
    end_time = time.time() + duration
    files = []
    min_remaining = 15  # don't bother restarting for less than this many seconds

    while end_time - time.time() > min_remaining:
        started_any = False
        for stream_url in candidate_streams(source_type, urls):
            remaining = end_time - time.time()
            if remaining <= min_remaining:
                break
            started_any = True
            output_file = new_output_path(name)
            log(f"Stream URL: {stream_url}")
            log(f"Recording to {output_file} for {remaining / 60:.1f} min...")
            code = record_stream(ffmpeg_bin, stream_url, output_file, remaining)

            if os.path.exists(output_file) and os.path.getsize(output_file) > 0:
                files.append(output_file)
            elif os.path.exists(output_file):
                os.remove(output_file)

            # Live HLS starts a few segments in the past and ffmpeg reads those faster than
            # real time, so judge completion by the recorded length, not the wall clock.
            got = media_duration(ffmpeg_bin, output_file) if os.path.exists(output_file) else 0
            if code == 0 and got >= remaining - 5:
                return files
            left = end_time - time.time()
            log(f"ffmpeg stopped early (exit code {code}, recorded {got:.0f}s, {left:.0f}s left); trying again...")
            if left <= min_remaining:
                break
        if not started_any:
            log("No stream available; retrying in 10s...")
        time.sleep(10)

    return files


# ------------------------------------------------------------------------ main

def parse_args(channels):
    parser = argparse.ArgumentParser(description='Record a radio live stream')
    parser.add_argument('--channel', choices=sorted(channels), default=DEFAULT_CHANNEL,
                        help=f'Channel to record, from channels.json / channels.local.json '
                             f'(default: {DEFAULT_CHANNEL})')
    parser.add_argument('--list-channels', action='store_true',
                        help='List available channels and exit')
    parser.add_argument('--duration', type=int, default=7200,
                        help='Recording duration in seconds (default: 7200 seconds / 2 hours)')
    parser.add_argument('--url', type=str, default=None,
                        help='Custom stream/page URL. Overrides the channel URLs.')
    parser.add_argument('--type', choices=CHANNEL_TYPES, default='direct',
                        help='How to treat --url: direct stream URL, or KBS on-air page (default: direct)')
    parser.add_argument('--name', type=str, default=None,
                        help='Filename prefix for the recording (default: channel name)')
    parser.add_argument('--upload', action='store_true',
                        help='Upload to Google Drive and delete the local file afterwards. '
                             'Requires Google Drive API credentials. (default: False)')
    parser.add_argument('--auth', action='store_true',
                        help='Log in to Google Drive (opens a browser), save token.pickle, and exit')
    parser.add_argument('--ffmpeg', type=str, default='ffmpeg',
                        help='ffmpeg command name or path (default: ffmpeg)')
    args = parser.parse_args()
    if not args.list_channels and not args.auth and not args.url and args.channel not in channels:
        parser.error(f"channel '{args.channel}' is not defined in channels.json or channels.local.json")
    return args


def main():
    try:
        channels = load_channels()
    except ValueError as e:
        log(f"Error in channel list: {e}")
        return 1

    args = parse_args(channels)

    if args.list_channels:
        if not channels:
            print("No channels defined. Add them to channels.json or channels.local.json.")
        for key, ch in channels.items():
            print(f"{key:10s} {ch['label']}  [{ch['type']}, from {ch['source']}]")
            for url in ch['urls']:
                print(f"           {url}")
        return 0

    if args.auth:
        get_google_drive_service(interactive=True)
        log(f"Google Drive login OK. Token saved to {TOKEN_FILE}")
        return 0

    if args.url:
        source_type, urls = args.type, [args.url]
        name = args.name or "custom"
    else:
        channel = channels[args.channel]
        source_type, urls = channel['type'], channel['urls']
        name = args.name or channel['name']

    os.makedirs(RECORDINGS_DIR, exist_ok=True)

    try:
        ffmpeg_bin = find_ffmpeg(args.ffmpeg)
    except FileNotFoundError as e:
        log(f"Error: {e}")
        return 1

    log(f"Channel: {args.channel if not args.url else 'custom'}, duration: {args.duration}s")
    files = record(source_type, urls, name, args.duration, ffmpeg_bin)

    if not files:
        log("Recording failed: nothing was recorded.")
        return 1

    if args.upload:
        failed = False
        for f in files:
            log(f"Uploading {f} to Google Drive...")
            if upload_to_drive(f):
                delete_local_file(f)
            else:
                failed = True
        if failed:
            return 1
    else:
        log("Google Drive upload is disabled. Recording saved locally only.")

    log("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
