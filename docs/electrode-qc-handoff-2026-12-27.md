# Bad electrode QC, for Hitesh

Branch `qc/bad-electrode-removal`, cut from `origin/main`. One commit, touching
`orchestration/report/build_report.py` and adding
`docs/electrode-qc-2026-12-27.md`. Nothing is pushed and nothing is deployed.

## Why

Across the organoid projects, 424 of 949 Network recordings are marked
`artifact_dominated` and dropped from every analysis. Looking inside them, the
median well has 105 active channels of which **4** are above the threshold, and
those 4 carry **97.5 per cent** of the spikes. The other ~93 channels are
ordinary. We are discarding whole wells because of a handful of dead electrodes.

Per-channel mean rates are cleanly bimodal. The biological mode peaks at 3 to
5 Hz and dies away by 30 Hz. Only 0.09 per cent of channels (159 of 173,289)
fall between 30 and 100 Hz. A second mode starts above 100 Hz and most of it
sits above 1000 Hz, which is 390,000 spikes on one electrode in five minutes.

Because the modes are separated by an empty band, the exact cut does not matter:
anything from 30 to 100 Hz changes the verdict on about one well in three
hundred. Full tables in the docs file.

## What the commit does

- `ARTIFACT_HZ` 100.0 to 50.0, with the evidence in a comment.
- Adds `MIN_CLEAN_CHANNELS = 25`.
- Channel statistics (`spiking_channels`, `channels_ge_0.1Hz`, `fr_median_hz`,
  the quartiles) now come from the surviving electrodes rather than all of them.
- New columns `excluded_channels`, `clean_channels`, `clean_spikes`,
  `analysable`.
- The flag now says what was removed and what is left, instead of condemning the
  well. `artifact_dominated` is kept so nothing downstream breaks.

## What it does NOT do, and this is the important part

**Burst measures are untouched and still contaminated.** `build_report.py` takes
them straight from `network_results.json`:

```python
nb = res["network_bursts"]["metrics"]
row["nb_rate_per_min"] = 60.0 * (nb.get("burst_rate_hz") or 0.0)
```

The analysis wrote those with every channel included. Burst detection runs off
the population rate across channels, and one 1300 Hz electrode dominates that
trace by itself, so `nb_rate_per_min`, `nb_burst_duration_s_mean` and
`nb_participation_fraction_mean` are still wrong in exactly the wells this
change is meant to rescue.

The real fix is in `MEA-Analysis`, before burst detection: exclude those
electrodes from the population rate and from the participation denominator.
There is already a `bad_channels.json` hook that `build_report.py` reads and
nothing in `MEA-Analysis` ever writes, so the slot exists and is empty. That
change needs the affected wells re-analysed, so it should be planned as its own
pass rather than folded into this one.

## Timing

Nineteen dates were queued through the Bench on 27 December and are still
running. Merging this mid-run would give one corpus analysed two ways. Best
after the queue drains, then rebuild the reports, which does not need the
recordings again.

## Checks done

- The file compiles.
- Every replacement asserted a unique match, so the patch cannot have landed in
  the wrong place.
- Not run against real wells yet. Worth rebuilding one finished project's report
  on the branch and diffing the tables before merging.
