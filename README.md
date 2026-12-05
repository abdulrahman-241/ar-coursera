# ar-coursera-dl

Download your enrolled Coursera courses for offline study in a clean
**Course → Week → Lesson** layout that mirrors Coursera, with an offline
`index.html`, syllabus, transcripts, subtitles, readings, and a `--verify`
completeness check.

> **Unofficial tool.** This project is not affiliated with or endorsed by
> Coursera. Use it only for personal backup of courses you are legitimately
> enrolled in and have legal access to. Respect Coursera's Terms of Service
> and the rights of course creators — do not redistribute downloaded content.

## Features

- **Interactive mode** — run it with no flags and pick from your enrolled courses.
- **CLI mode** — list courses, or download one course, a whole specialization,
  or all enrolled courses. A course/specialization can be given as a slug or a
  full Coursera URL.
- **Coursera-mirror layout** — weeks and lessons in Coursera order, with an
  offline `index.html` per course (Video / Reading / Quiz / Lab badges,
  duration, Graded / Optional / Locked marks, links to the local files),
  a course `README.md`, a `syllabus.md`, and a `README.md` per week.
- **Course metadata kept** — description, learning objectives, time
  commitment, graded/optional status, and choice-group names.
- **Videos, subtitles, and transcripts** — videos with `.srt`/`.vtt` subtitles
  and a plain-text `.txt` transcript next to each video. Readings are saved as
  HTML, with attachments downloaded alongside.
- **Nothing silently missing** — quizzes, assignments, peer reviews, and labs
  get placeholder files with their details and Coursera link, and every course
  writes `_manifest.json`, `_download_report.md`, and `_missing.txt`.
- **Provably complete** — `--verify` checks a finished download against its
  manifest, without needing to log in again.
- **Resumable** — already-downloaded files are skipped, truncated files are
  resumed and size-checked, and failed videos get a retry pass.

## What a downloaded course looks like

```text
coursera-downloads/
└── Machine Learning/
    ├── index.html            ← open this first, the offline course page
    ├── README.md             ← instructor, level, what you'll learn
    ├── syllabus.md
    ├── _manifest.json
    ├── _download_report.md
    ├── _missing.txt
    ├── 01 - Week 1 Introduction/
    │   ├── README.md
    │   ├── 01 - What is Machine Learning/
    │   │   ├── 01 - Welcome.mp4
    │   │   ├── 01 - Welcome.en.srt
    │   │   ├── 01 - Welcome.en.txt       ← transcript
    │   │   ├── 02 - What is ML.html       ← reading
    │   │   └── 03 - Quiz 1.info.md       ← quiz placeholder
    │   └── 02 - Linear Regression/
    │       ├── 01 - Model Representation.mp4
    │       └── 02 - Cost Function.mp4
    └── 02 - Week 2 Regression/
        └── ...
```

## Requirements

- Python **3.10 or newer**
- `requests`, `rich`, and `yt-dlp` (installed for you by the setup script)
- Optional: `ffmpeg`, which helps yt-dlp merge video and audio into one `.mp4`

## Installation

Clone the repository, then run the setup script for your system.

**Ubuntu / Debian / Linux**

```bash
sudo apt install python3 python3-venv python3-pip ffmpeg
git clone https://github.com/<your-username>/ar-coursera-dl.git
cd ar-coursera-dl
chmod +x setup.sh
./setup.sh
```

**Windows**

```bat
git clone https://github.com/<your-username>/ar-coursera-dl.git
cd ar-coursera-dl
setup.bat
```

**Manual install (any system)**

```bash
pip install -r requirements.txt
python coursera-dl.py --help    # use python3 on Linux/macOS
```

## Authentication

This tool signs in with the `CAUTH` cookie from your own Coursera browser
session, so it also works with Google SSO and MFA logins.

1. Log in to [coursera.org](https://www.coursera.org) in your browser.
2. Press **F12** → **Application** → **Cookies** → `https://www.coursera.org`.
3. Copy the value of the cookie named **`CAUTH`**.

> ⚠️ Your CAUTH value is a login session credential. **Never share it, never
> paste it into an issue or chat, and never commit it to git.** The
> `.gitignore` in this repo blocks cookie files and downloaded courses, but
> it cannot protect a value you paste into a file yourself.

The safest way to use it is through an environment variable, so it stays out
of your shell history and process list:

```bash
# Linux / macOS — lasts only for this terminal session
export COURSERA_CAUTH="paste-your-value-here"
./coursera-dl --list
```

```powershell
# Windows PowerShell — lasts only for this terminal session
$env:COURSERA_CAUTH = "paste-your-value-here"
.\coursera-dl.bat --list
```

Alternatively, export a `cookies.txt` file from your browser and pass
`--cookies cookies.txt`. Cookie sessions expire, so extract a fresh one if
authentication starts failing.

## Usage

### Interactive mode

```bash
./coursera-dl          # Linux/macOS
coursera-dl.bat        # Windows
```

### CLI mode

```bash
# List your enrolled courses
./coursera-dl --list

# Download one course by slug or full URL
./coursera-dl --course machine-learning
./coursera-dl --course https://www.coursera.org/learn/machine-learning

# Download a full specialization
./coursera-dl --spec deep-learning

# Download all enrolled courses to a chosen folder
./coursera-dl --all -o ~/my-courses

# Readings only, skip videos
./coursera-dl --course python-for-everybody --skip-videos
```

A good first run is one small course rather than `--all`: download it, open
its `index.html` to check the layout, then verify it.

### Verify a download

```bash
./coursera-dl --verify -o ./coursera-downloads
```

`--verify` needs no login. It finds every `_manifest.json` under the output
folder — including courses nested inside a specialization folder — and
reports anything missing, failed, or skipped. If it finds no manifest at
all, it errors instead of claiming success, so check the `-o` path if that
happens. Anything incomplete is also listed in the course's `_missing.txt`.

### CLI reference

```text
Authentication (optional in interactive mode):
  --cauth TOKEN         CAUTH cookie value (prefer COURSERA_CAUTH env var)
  --cookies FILE        Path to cookies.txt or JSON cookies file

Actions (omit all for interactive mode):
  --list, -l            List all enrolled courses
  --course, -c SLUG     Download a course by slug or URL
  --spec, -s SLUG       Download a specialization by slug or URL
  --all, -a             Download ALL enrolled courses
  --verify              Verify downloaded courses in -o against _manifest.json

Options:
  -o, --output DIR      Output directory (default: ./coursera-downloads)
  --skip-videos         Skip video downloads
  --no-subtitles        Skip subtitles
  --overwrite           Overwrite existing files
  -v, --verbose         Debug output
  --version             Show version and exit
```

## Limitations

- **Labs** are saved as instructions/metadata only — the actual lab
  environment and `.ipynb` files are not available through the API this
  tool uses.
- **Quizzes and assignments** are saved as instruction placeholders with a
  link back to Coursera; the questions themselves are not downloadable files.
- **Readings** are saved as HTML. Print to PDF from your browser if you need
  a PDF copy.
- Locked or DRM-protected items cannot be downloaded; they are reported in
  `_missing.txt` rather than silently skipped.

## Troubleshooting

| Problem | Likely cause / fix |
|---|---|
| `Authentication required` | `COURSERA_CAUTH` is not set in this terminal — export it again, or use `--cookies`. |
| `Authentication failed` | CAUTH has expired — extract a fresh one from your browser. |
| `Course not found` | Check the slug with `--list`, and make sure you are enrolled. |
| `No course materials` | You may not be enrolled, or the course has not started yet. |
| `--verify` finds no manifest | The `-o` path is wrong, or the course was downloaded with an older version. |
| `403 Forbidden` | Rate limited — wait a few minutes and retry. |

## Security notes

- The tool makes read-only requests to Coursera for content you can already
  access in your browser.
- Your CAUTH value is passed to yt-dlp through a temporary cookies file that
  is deleted afterwards, never as a command-line argument.
- Downloaded courses, cookie files, and `.venv` are covered by `.gitignore`.
  Keep it that way if you fork this repo.

## Changelog

See [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE) — free for personal educational backup. The license covers
this tool's code only, not any course content you download with it.
