# Lionbox Downloader

Downloads a whole Box / Lionbox shared folder (for example
`https://lion.app.box.com/s/.../folder/...`) in one go, on **Windows and macOS**.

It does what the Box website can't do for a share this size:

| Box website | Lionbox Downloader |
|---|---|
| Zip downloads of a big folder fail or have to be split by hand | Lists every folder itself and downloads files one by one, so there is no size or file-count limit |
| A dropped connection means starting the zip again | **Resumes** each file from the exact byte it stopped at |
| Someone has to click through each folder | Gets the whole tree, keeping the same folder structure |
| Closing the laptop loses the download | Progress is saved continuously; press Start again (even days later) to carry on |
| One file at a time | Several files in parallel (default 4, up to 16) |

It only uses the share link the way the Box website does, with no login. If
the owner has turned downloads off for a file, that file is skipped and
listed in the report. Nothing is uploaded or changed on Box.

---

## Download (no GitHub account needed)

* **Windows 10/11:** [Lionbox-Downloader-Windows.zip](https://github.com/BireshwarChakravarty/Lionbox-Downloader/raw/claude/cool-rubin-w88q9y/downloads/Lionbox-Downloader-Windows.zip)
* **Mac with an Apple chip (M1 to M4):** [Lionbox-Downloader-macOS-AppleSilicon.zip](https://github.com/BireshwarChakravarty/Lionbox-Downloader/raw/claude/cool-rubin-w88q9y/downloads/Lionbox-Downloader-macOS-AppleSilicon.zip)
* **Older Intel Mac:** [Lionbox-Downloader-macOS-Intel.zip](https://github.com/BireshwarChakravarty/Lionbox-Downloader/raw/claude/cool-rubin-w88q9y/downloads/Lionbox-Downloader-macOS-Intel.zip)

---

## Quick start: the ready-made app (no Python needed)

1. Download the build for your computer from the links above (or from the
   **Releases** page, if one has been published):
   * **Windows 10/11:** `Lionbox-Downloader-Windows`, which contains `Lionbox Downloader.exe`
   * **Mac with an Apple chip (M1 to M4):** `Lionbox-Downloader-macOS-AppleSilicon`
   * **Older Intel Mac:** `Lionbox-Downloader-macOS-Intel`
   * Mac builds are a zip containing `Lionbox Downloader.app`. Unzip it and
     drag the app to Applications.
2. First launch only:
   * **Windows:** if SmartScreen says "Windows protected your PC", click
     **More info**, then **Run anyway**. The app isn't code-signed.
   * **Mac:** right-click (or Control-click) the app, choose **Open**, then
     **Open** again. If macOS says the app "is damaged", open Terminal and run
     `xattr -dr com.apple.quarantine "/Applications/Lionbox Downloader.app"`
     (use the path where you put the app).
3. In the window:
   1. Paste the shared link.
   2. Choose **Save to**: a drive with enough free space (see "Disk space" below).
      On Windows, keep this path short (for example `D:\Lionbox`), because
      some of the share's folder paths are very long.
   3. Click **1. Scan folders**. This lists every folder and file on the share
      without downloading anything. Very large shares can take 10 to 30 minutes
      to scan.
   4. Untick any top-level folders you don't need.
   5. Click **2. Start download**.

You can click **Pause** or close the window at any time. Open the app again
later, press **2. Start download**, and it carries on where it stopped. Files
that are already complete are never downloaded twice.

## Running it with Python (alternative)

If you have Python 3.9 or newer
([python.org](https://www.python.org/downloads/)), you don't need the app:

* **Windows:** double-click `Start (Windows).bat`
* **Mac:** double-click `Start (Mac).command`
* **Either:** `python3 start.py`

No extra packages are needed; only Python's standard library is used.

### Command line (for servers, or for leaving it running unattended)

```bash
python3 start.py "https://lion.app.box.com/s/<code>/folder/<id>" --dest "/Volumes/BigDrive/Lionbox" --forever
```

Useful options:

| Option | Meaning |
|---|---|
| `--dest PATH` | Where to save (default: current folder) |
| `--workers N` | Files downloaded at the same time, 1 to 16 (default 4). Use more on fast office internet and fewer on weak Wi-Fi. |
| `--include "REMCL"` | Only download this sub-folder. Repeat the option for several. A deeper path also works: `--include "Reports/Monthly report"`. |
| `--list` | Scan only, then print each top-level folder with its size and file count |
| `--rescan` | Ask Box again for new or changed files (by default the first full scan is reused) |
| `--forever` | Keep going until everything is downloaded, retrying failed files every 10 minutes |

Press **Ctrl+C** once to pause cleanly. Run the same command again to resume.

## Splitting the work across the team

Everyone can download different folders at the same time to finish sooner:

* Person A ticks only `Social Media & Non-Social Media Assets` (about 318 GB, 14,269 files)
* Person B ticks only `RITES Album` (about 97 GB, 7,381 files)
* Person C ticks everything else (about 89 GB, 6,210 files)

These figures are from the RITES_Official share, which held 27,860 files
(about 502 GB as Windows counts it, or 539 GB as macOS counts it) when it was
scanned in December 2026.

Each machine's downloaded tree keeps the share's folder structure, so the
results can be copied together onto one drive afterwards.

## Disk space

The whole share is several hundred GB. The app shows the total after
scanning, and it warns you before starting if the drive is too small. A large
external drive works fine. On a Mac, use an exFAT- or APFS-formatted drive,
not FAT32, which can't hold files over 4 GB.

## What gets written to the Save to folder

* `<Shared folder name>/...` is the downloaded files, in the same structure as on Box.
* `*.part` files are downloads still in progress. They are completed
  automatically on the next run.
* `.lionbox-<code>.sqlite` is the saved progress. Don't delete it until
  everything is done; it is what lets the app resume without re-scanning.
* `lionbox-download.log` is a log of everything that happened.
* `lionbox-failed-files.txt` lists any files that still failed after all
  retries, and why. Press Start again later to retry them.

File names that Windows can't store (characters like `: * ? " < > |`, or
names ending in a dot) are adjusted the same way on every computer. If two
names would clash, the second one gets its Box file ID added, for example
`photo (1388699828517).jpg`.

## Troubleshooting

* **"SSL certificate check failed" (Mac, Python version only):** open
  *Applications → Python 3.x* and run **Install Certificates.command**, or use
  the ready-made app.
* **"Box is rate limiting us":** the app slows down and waits automatically.
  If it happens a lot, lower the number of parallel downloads.
* **Computer going to sleep:** the app asks the system to stay awake while
  it's downloading. On laptops, keep the charger plugged in.
* **Link stops working (HTTP 403 / 404):** the share has probably expired or
  been changed. Ask the owner for a new link. Files you already downloaded
  are kept.

## For developers

```bash
python3 -m unittest discover -s tests -v   # offline tests using a fake Box server
```

GitHub Actions (`.github/workflows/build.yml`) runs the tests on Windows,
macOS and Linux and builds the standalone apps with PyInstaller on every
push.

To publish a public Release with download links that work without a GitHub
login, either push a tag such as `v1.0.0`, or go to **Actions → Test and
build apps → Run workflow**, enter `v1.0.0` in *release_tag* and click
**Run workflow**.
