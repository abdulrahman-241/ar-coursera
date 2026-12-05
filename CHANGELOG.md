# Changelog

## 2.3.0 — Coursera-mirror layout

### Added

- **`index.html` per course** — an offline course page with the header,
  weeks in order, lessons, Video / Reading / Quiz / Lab badges, duration,
  Graded / Optional / Locked tags, choice-group tags, links to each local
  file and transcript, and failed items marked rather than hidden.
- **`README.md` per course and per week** — course description, workload,
  language, week description, learning objectives, and time commitment.
- **`syllabus.md`** — the full syllabus in Coursera order, with item type,
  time, and status.
- **Course metadata is kept** — description, time commitment, optional and
  graded status, learning objectives, and item-group names are stored in
  `_course_structure.json` and `_manifest.json` instead of being dropped.
- **Transcript `.txt` next to every video** — generated from the subtitles
  with timestamps stripped. (`.srt` = timed captions, `.vtt` = web captions,
  `.txt` = plain transcript.)
- **Richer quiz/assignment placeholders** — time, graded/optional status,
  group, and the Coursera link.
- **Specialization index** — `index.html` and `README.md` in the
  specialization folder, listing its courses in Coursera order.

### Fixed

- **`--verify` false pass on empty folders** — an empty folder, or one with
  no `_manifest.json`, previously reported "complete" and exited 0. It now
  errors and exits 1. It also finds courses nested inside specialization
  folders and accepts `-o` pointing straight at a single course folder.
- **`--verify` false pass on failed/skipped items** — items recorded as
  failed or skipped have no files and were counted as OK. They are now
  reported as missing/incomplete with their reason. Reading attachments are
  recorded in `_manifest.json` so they are verified too.
- **Full URLs on the CLI** — `--course https://www.coursera.org/learn/<slug>`
  and `--spec https://www.coursera.org/specializations/<slug>` now extract
  the slug, as interactive mode already did.

## 2.2.0 — Provably complete downloads

### Added

- **Proof of completeness** — each course writes `_manifest.json`,
  `_download_report.md`, and `_missing.txt`, and the new `--verify` mode
  checks a finished download without logging in or re-downloading.
- **Placeholders for non-file items** — quizzes, assignments, peer reviews,
  and discussions each get a `NN - Name.info.md` file, so the folder mirrors
  the course 1:1 and nothing vanishes silently.
- **Retry pass** — failed videos are retried once at the end of each course,
  and the manifest is updated if the retry succeeds.
- `requirements.txt`.

### Fixed

- **Truncated files treated as done** — downloads now use a Content-Length
  check, HTTP Range resume, and a final size check instead of skipping any
  non-empty file.
- **CAUTH leaking into the yt-dlp command line** — it is now passed through
  a temporary cookies file that is deleted afterwards.
- **Setup scripts** — `setup.sh` installs yt-dlp inside the virtual
  environment; `setup.bat` Python detection was fixed.
- **Authentication false failures** — falls back to the memberships endpoint
  when the permissions endpoint returns 403 for some learners.
- **Enrolled-course listing** — accepts both linked-key spellings Coursera
  returns, and course materials are fetched with the correct query type.
- **Reading attachments** — broken asset tags in reading HTML are replaced
  with links to the downloaded attachment files.
- **Empty folders** — lessons/modules with nothing downloadable are pruned.

## 2.1.0

- Interactive and CLI modes, CAUTH and `cookies.txt` authentication,
  Course / Week / Lesson folder layout, resume support, and fallbacks for
  materials, video, and supplement downloads.
