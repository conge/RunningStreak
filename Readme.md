On 01-01-2016, I decided to run at least one mile a day every day for the rest of my life. 

And I keep a record here, as a method to keep myself motivated. I also write short posts weekly in Chinese to reflect on my running. [->Link to all my current posts<-](https://conge.github.io/category/#%E6%8A%98%E8%BF%94%E7%82%B9) and [my daily running page](https://conge.github.io/running_page/).

See my running records below:

[2016](https://github.com/conge/RunningStreak/blob/master/runningRecords2016.csv), [2017](https://github.com/conge/RunningStreak/blob/master/runningRecords2017.csv), [2018](https://github.com/conge/RunningStreak/blob/master/runningRecords2018.csv), [2018 Reload](https://github.com/conge/RunningStreak/blob/master/runningRecords2018_reload.csv), [2019](https://github.com/conge/RunningStreak/blob/master/runningRecords2019.csv), [2019_reload](https://github.com/conge/RunningStreak/blob/master/runningRecords2019_reload.csv),  [2020](https://github.com/conge/RunningStreak/blob/master/runningRecords2020.csv), [2021](https://github.com/conge/RunningStreak/blob/master/runningRecords2021.csv), [2022](https://github.com/conge/RunningStreak/blob/master/runningRecords2022.csv), [2023](https://github.com/conge/RunningStreak/blob/master/runningRecords2023.csv), [2024](https://github.com/conge/RunningStreak/blob/master/runningRecords2024.csv), [2025](https://github.com/conge/RunningStreak/blob/master/runningRecords2025.csv), [2026](https://github.com/conge/RunningStreak/blob/master/runningRecords2026.csv) and [2027](https://github.com/conge/RunningStreak/blob/master/runningRecords2027.csv).

My inspiration came from the [United States Running Streak Association, Inc.][1], although I am not a member but the Association are full of people who keep running as part of their daily routine.

### Visuals of my running history: 2016 - now

![](./overview_plot.png)

### Summary of my running history:

![](./yearly_overview.png)

### Updating the records

One row per run in `runningRecords<year>.csv`, newest first, with every run on
the same day sharing a single streak number. `streak#` counts consecutive days
since the last break: each `*_reload.csv` file marks a restart, and the counter
begins again at 1 the day running resumes.

#### The daily row, by hand

1. After the run, take one photo at the return point and sync it from the
   phone to the computer (I go through OneNote).
2. Save that photo as `ReturnPoints/YYYYMMDD.webp` — longest side 1080 px,
   WebP quality ~80. `sips` cannot write WebP, so use the script below or any
   image converter.
3. Insert the row directly under the header, newest first:

   | streak# | date | startTime | runningTime(min) | Distance(mile) | Shoes | temperature(C) | weather |
   | --- | --- | --- | --- | --- | --- | --- | --- |
   | 2540 | 20261103 | 11:25 pm | 19.83 | 2.14 | SL2 | 06 | Cloudy |

   - `streak#` — previous day's number + 1; a second run on the same day reuses
     the same number.
   - `date` — `YYYYMMDD`, `startTime` — `hh:mm am/pm` (lower case, zero padded),
     `runningTime(min)` — minutes, `Distance(mile)` — two decimals.
   - `Shoes` is recorded manually. `temperature(C)` and `weather` come from
     the hourly weather record for the run's start time when available.
   - Use `Sunny`, `Cloudy`, `Rainy`, `Snowy`, `Foggy`, `Hazy`, `Icy`, or
     `Windy` for weather. Normalize `Clear`/`Fair` to `Sunny`, `Rain` to
     `Rainy`, `Snow` to `Snowy`, `Fog` to `Foggy`, smoke/smog terms to `Hazy`,
     and detailed cloudy labels to `Cloudy`. `Indoor` is retained as a
     historical indoor-run marker.
   - The CSV also has `record_id`, `source`, and `source_id` columns. Do not
     edit these for existing rows. When adding a manual row, leave all three
     blank; the next `sync_runs.py` run assigns a stable manual ID.
4. Keep the file UTF-8 **with BOM** and LF line endings, otherwise the diff
   rewrites every line.

#### Initializing activity IDs

Run the migration in preview mode first, then apply it after reviewing the
matches:

```sh
python3 migrate_run_ids.py --dry-run
python3 migrate_run_ids.py --apply
```

Rows uniquely matched by start time, distance, and duration get a
`running_page` source and the activity's `run_id` as `source_id`. Unmatched or
ambiguous historical rows are retained as `legacy`; this only means their
original source could not be verified and does not imply the run was not
recorded.

#### Syncing and reconciling activities

Date, start time, duration and distance can be pulled from the
[running_page](https://github.com/conge/running_page) activities feed, and
temperature/weather from the Open-Meteo historical archive:

```sh
python3 sync_runs.py --dry-run     # preview
python3 sync_runs.py               # append + refresh activities.json
```

Sync checks `source_id` across all running record CSVs, so an activity already
recorded in any year/file is not added again. It also checks for likely matches
among `manual`/`legacy` rows and skips them for review rather than merging
automatically. Existing rows are never overwritten; upstream changes to their
start time, duration, or distance are reported by the preview. Activities
whose distance rounds to `0.00` miles are reported and skipped.

An unrecorded activity on a date already present reuses that day's `streak#`.
New days after the latest record continue the streak only when consecutive;
after a date gap the counter starts at 1. A historical activity before the
latest date is skipped if its date has no CSV row, because its streak cannot be
inferred safely. Add that record manually after deciding the correct date and
streak. New rows leave `Shoes` empty; fill those in afterwards — either by
hand, or in bulk when the habit has been steady:

```sh
python3 fill_shoes.py --dry-run --default Barefoot --rain SL2 \
    --set 20260611:20260731 SL2 \
    --set 20260807:20260808 "Boston 12"
```

`--default` fills every remaining blank cell, `--rain` overrides the wet days,
and the `--set` ranges win over both, in the order given.

Return point photos are picked from the phone camera roll: a day with a single
photo on disk always uses it, otherwise the photo closest to the middle of the
run wins, and days with several candidates are left for me to choose.

```sh
python3 update_return_points.py --since 20260101 --dry-run
python3 update_return_points.py --pick 20260418 IMG20260418192943.jpg
python3 update_return_points.py --skip 20260511
```

`--pick` overrides the automatic choice for one day, `--skip` records a day that
should stay empty (kept in `ReturnPoints/.skipped`) so it is not suggested
again. The script only ever fills days that have no image yet.

Finally re-knit `Analysis/runningAnalysis2020.Rmd` — it reads every
`runningRecords*.csv` and rewrites `overview_plot.png` and
`yearly_overview.png`:

```sh
Rscript -e 'rmarkdown::render("Analysis/runningAnalysis2020.Rmd")'
```

That also refreshes `Analysis/runningAnalysis2020.nb.html`. To update only the
two plots, send the notebook somewhere else:

```sh
Rscript -e 'rmarkdown::render("Analysis/runningAnalysis2020.Rmd", output_file = "/tmp/rk.html", quiet = TRUE)'
```

`render()` switches to the Rmd's own directory, so it works from the repo root
or from `Analysis/`. The `--no-highlight deprecated` warning from pandoc is
harmless. `yearly_overview.png` carries a `Sys.Date()` caption, so it shows a
diff on every knit even when the numbers did not change.

[1]:http://www.runeveryday.com
