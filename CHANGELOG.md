# Changelog

## Not released yet

### Fixed

- A name that was found after you marked its site as suspicious was exported as if you had reviewed it. It now stays out until you mark the site again.
- A site you marked as clean stayed hidden for good, also when it later got a much worse name. It now comes back as new, with your earlier note.
- `review` crashed on names with Cyrillic letters when its output went to a file or another program on Windows.
- `check` could not use a names file saved by Notepad with a UTF-8 mark, or written by Windows PowerShell.
- An answer that was cut off on the way was read as if it were whole. It is now asked again.
- `mark` during a scan could fail with "database is locked". It now waits.
- A broken data file, or an export while the CSV is open in Excel, gives a short message instead of a traceback.
- Excel shows Arabic notes in the CSV the right way.

### Added

- `review <site>` shows one site with all its names.
- `mark` and `review` take any listed name, not only the site.

The data file is upgraded the first time you run this version. An older version can't open it after that.

## 0.1.0

First version.
