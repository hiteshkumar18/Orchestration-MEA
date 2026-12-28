# Bad electrode QC, for Hitesh

Branch `qc/bad-electrode-removal`, cut from `origin/main`. Two commits, touching
`orchestration/report/build_report.py`, two lines of the report skills, and
adding `docs/electrode-qc-2026-12-27.md`. Nothing is pushed and nothing is
deployed. The second commit corrects three things in the first after a
verification pass the same evening, listed at the end of this note.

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
  `analysable`. `analysable` is true when at least 25 **spiking** channels
  survive. `clean_channels` counts every surviving row of `unit_stats.csv`,
  silent ones included, so it is not what the floor uses.
- `bursty_channels` and `bursty_pct` are computed on the surviving electrodes.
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
`build_report.py` already reads a `bad_channels.json` per well.

The lab repository already writes that file. `BenShalomLab/MEA-Analysis` has
detected bad channels in `mea_preprocessing.py` and written `bad_channels.json`
since commit `b948506` of 8 September 2026, and `mea_sorting.py` carries a
last-resort 100 Hz filter for detection-only runs. Stuart does not run that
code. On 27 December it was running `hiteshkumar18/MEA-Analysis` at `b782cd7`,
a lineage that forked before `b948506` and never writes the file, which is why
the `bad_channels` column is empty in every table. So the analysis-side fix may
be a merge of the two lineages rather than new code. That is open decision 4 in
`Nextflow_Line_Workflow_Plan.md`, which pipeline code the cluster runs.

Either way the affected wells need re-analysing, so it should be planned as its
own pass rather than folded into this one.

The size of the error was measured on 27 December. The real detector was run on
30 artifact dominated wells on Stuart with and without the hot electrodes.
Burst rate moved by more than 20 per cent in 15 of the 30, median change 24 per
cent. On wells that already pass, removing those electrodes changed nothing
that matters.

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

## Corrected in the second commit

1. **`bad_channels.json`.** The first commit and the first version of this note
   said nothing in `MEA-Analysis` writes it. That was wrong, see above. The lab
   repository writes it and the lineage on Stuart does not.
2. **The 25 channel floor.** The proposal counts 532 of 820 artifact dominated
   recordings as keeping 25 clean channels, meaning spiking channels. The first
   commit's `analysable` counted every surviving row, silent channels included,
   which gives 654. The two disagree on 122 recordings. The code now uses
   spiking channels and matches the proposal.
3. **Leftovers.** `bursty_pct` was still computed over all channels, and the
   report page still said noisy channels were "reported, not excluded" and that
   burst detection was "much less affected". All three are fixed, in
   `build_report.py` and in the two report skill files, which also named the old
   100 Hz threshold.
