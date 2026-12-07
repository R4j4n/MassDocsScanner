# MassDocsScanner

A macOS desktop app for scanning stacks of paper documents quickly with a handheld iPhone.

You hold the iPhone over a page lying on a table. The app finds the page in the live picture, waits for a steady and sharp moment, takes the scan, flattens and crops it like a scanner app would, and saves it as a PDF named after the date it belongs to. Then it moves to the next date and waits for the next page.

Everything is saved on the Mac. Nothing is uploaded anywhere, and nothing is stored on the iPhone.

## What you need

- A Mac with macOS 13 or later
- An iPhone that works as a webcam through Continuity Camera (iOS 16 or later)
- Python 3.11 or later

## Install

1. Open Terminal and go to the project folder:

   ```bash
   cd ~/Documents/GitHub/MassDocsScanner
   ```

2. Create a virtual environment and activate it:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

3. Install the dependencies:

   ```bash
   pip install -r requirements.txt
   ```

## Run

```bash
source .venv/bin/activate
python main.py
```

The first time, macOS asks whether Terminal (or your IDE) may use the camera. Click **Allow**.

## Camera permission

If the preview stays black or says the camera is not available:

1. Open **System Settings > Privacy & Security > Camera**.
2. Turn on the switch for the app you start MassDocsScanner from: **Terminal**, **iTerm**, **Visual Studio Code**, **PyCharm**, and so on.
3. Quit that app completely (Cmd+Q) and open it again. The permission only takes effect after a restart.
4. Start MassDocsScanner again.

If the app you use is not in the list, run `python main.py` from it once so that macOS shows the permission question.

## Using the iPhone as the camera (Continuity Camera)

- The iPhone and the Mac must be signed in to the same Apple Account, with Wi-Fi and Bluetooth turned on for both.
- On the iPhone: **Settings > General > AirPlay & Continuity > Continuity Camera** must be on.
- Keep the iPhone **locked** and **close to the Mac**. The Mac wakes its camera when the app asks for it.
- In MassDocsScanner, choose the iPhone in the **camera dropdown**. The app remembers your choice. If the names in the dropdown look wrong, try the other entries: the order comes from macOS and can change when cameras are added or removed.
- If the live picture is sideways or upside down (macOS cannot tell which way a phone held flat over the table is turned), press **Shift+R** or the **Rotate camera** button until the page is upright. The app remembers your choice.
- The app asks for the highest resolution the camera offers (3840x2160 first, then 1920x1080).
- If the phone disconnects (a call comes in, it moves too far away), the preview shows a message and the app reconnects by itself when the phone is back.

## Tips for handheld scanning

- Put the page on a **plain surface that looks different from the paper**: darker, lighter or another color all work (wood, a desk mat, a dark table). A matte surface is best. White paper on a white table cannot be found, and busy patterns (checks, stripes, a cluttered desk) confuse the outline.
- Use **even light** and avoid glare. Light from the side or from two sides works better than one lamp straight above.
- Hold the phone **30 to 40 cm** above the page, roughly parallel to it.
- Keep the **whole page in the frame**, with some table visible on every side.
- Hold still for about half a second. You do not have to be perfectly steady: the app keeps the sharpest picture from that moment.
- After the sound, swap the page. The app will not scan the same page twice.

## How it works

### 1. Projects

A project has a name, a base folder and a year. Use **Project > Projects…** to create, open, rename or delete projects. Each project keeps its settings in a `project.json` file inside its own folder, so backing up the folder backs up everything.

Deleting a project only removes it from the list, unless you tick the box to move its folder to the Trash as well.

### 2. Document templates

Each project has its own list of document templates (**Project > Templates…**). A template describes one kind of document, for example "Cash Report". It has a name, a mode, a start date, a default color mode and a default rotation.

| Mode | What it means |
| --- | --- |
| **DAILY** | Exactly one page per date. Every scan moves to the next date. |
| **MONTHLY** | One document per month with up to *max pages per month* pages. Pages are added to the current month. When the maximum is reached the app moves to the next month. Press **Next** to move on early. |
| **DAILY_MULTI** | One or more pages per date, with an optional *max pages per day*. Pages are added to the current date until you press **Next** or the maximum is reached. |

### 3. Scanning

1. Open a project.
2. Choose the template you are about to scan (dropdown, or keys **1** to **9**). The app continues at the date or month after the last saved file for that template.
3. Sort the stack by date, oldest first.
4. Point the phone at the first page. The outline of the page is drawn on the preview. It turns **green** when a scan is about to happen. You hear a short sound, the preview border flashes and a thumbnail of the result appears.
5. Put down the next page and keep going.
6. If a date has no document, press **X** to skip it. Skipped dates are written to `_skipped.csv` in the project folder and are left out of the completeness report.
7. When the stack is done, choose the next template.

If you go back to a date that already has a file and scan again, the app asks whether to **replace** the file or **add pages** to it.

### Keyboard shortcuts

Every shortcut also has a button on screen.

| Key | Action |
| --- | --- |
| Space | Scan now (manual capture) |
| Return or Right arrow | Next date or month |
| Left arrow | Previous date or month |
| X | Skip this date (no document) |
| U or Cmd+Z | Undo the last scan or skip |
| G | Go to a specific date |
| T | Auto capture on or off |
| 1 to 9 | Switch document template |
| R | Rotate (0, 90, 180, 270 degrees) |
| Shift+R | Rotate the camera picture |
| M | Change color mode |

### Color modes

- **Color**: the page as photographed, cropped and straightened.
- **Grayscale**: gray with shadows removed, for an even, near-white background.
- **B&W document**: pure black and white, best for printed text.

Landscape results are turned to portrait automatically (this can be turned off in Settings). The long side is limited to about 2500 pixels to keep files small.

## Where files go

```
<Project folder>/<Year>/<MM - MonthName>/<Template name>/
```

Examples:

```
AeroSports 2025/2025/01 - January/Cash Report/2025-01-05_Cash-Report.pdf
AeroSports 2025/2025/01 - January/Monthly Summary/2025-01_Monthly-Summary.pdf
```

- Each date (or each month, for MONTHLY templates) is **one PDF**. Several pages for the same date go into the same multi-page PDF.
- The page pictures are kept as JPEG files in a hidden `_pages` folder next to the PDFs. The PDF is rebuilt from them whenever a page is added or removed. Do not delete `_pages` if you still want to add or undo pages.
- With **Save JPEGs as well** turned on in Settings, a visible JPEG copy of each page is placed next to the PDF.
- Files are written to a temporary file first and then renamed, so an interrupted save never leaves a broken file.

## Tuning auto capture

Open **Project > Settings…** and leave it open next to the preview. The main window and the Settings window both show the live values, so you can see why a scan does or does not happen:

| Live value | What it tells you | If scans do not start |
| --- | --- | --- |
| Detected (hits out of recent frames) | Whether the page outline is found | Improve contrast: a surface that differs more from the paper, more light. Lower the minimum page area if the page is small in the frame. |
| Corner movement | How far the corners moved, as a share of the frame width | Raise the corner tolerance, or shorten the steady time. |
| Sharpness | How sharp the picture is | Lower the minimum sharpness, or add light so the phone uses a faster shutter. |
| Change | How different the page is from the last scanned one | Lower the change threshold if a new page is not recognised as new. Raise it if the same page is scanned twice. |

**Restore defaults** brings all values back to the starting point.

## Completeness report

**Project > Completeness report…** lists, for every template, each date or month from the template's start up to the chosen end date that has no file. Skipped dates are left out. **Export CSV…** saves the list.

## Where settings are stored

- App settings (camera, thresholds, recent projects): `~/Library/Application Support/MassDocsScanner/settings.json`
- Project and templates: `project.json` in the project folder
- Skipped dates: `_skipped.csv` in the project folder

## Troubleshooting

| Problem | What to try |
| --- | --- |
| Black preview or "camera not available" | Check the camera permission (see above) and restart Terminal or your IDE. |
| The iPhone is not in the camera list | Lock the phone, bring it close, check Wi-Fi and Bluetooth on both devices, then choose it again in the dropdown. |
| The Mac's built-in camera is shown instead | Choose another entry in the camera dropdown. |
| The outline jumps around or is missing | Use a plain surface that differs clearly from the paper, and keep the whole page in view with some of the surface visible on every side. |
| Nothing is scanned although the outline is green for a moment | Watch the live values: usually sharpness is below the minimum (add light or lower it). |
| The same page is scanned twice | Raise the change threshold in Settings. |
| A scan went to the wrong date | Press **U** to undo, use the arrows or **G** to go to the right date, then press **Space**. |

## Code layout

```
main.py                 start script
docscan/models.py       projects and templates
docscan/settings.py     app settings
docscan/project_store.py  project.json load and save
docscan/storage.py      folders, file names, pages, PDFs, skipped dates
docscan/sequencer.py    date and month stepping, resume position
docscan/report.py       completeness report
docscan/camera.py       background camera reader with reconnect
docscan/detection.py    page detection, sharpness, change measure
docscan/autocapture.py  decides when to scan
docscan/processing.py   crop, straighten, color modes, rotation
docscan/workers.py      background threads
docscan/controller.py   scanning logic behind the window
docscan/ui/             windows and dialogs
tests/                  automated tests
```

Run the tests with:

```bash
QT_QPA_PLATFORM=offscreen python -m pytest
```
