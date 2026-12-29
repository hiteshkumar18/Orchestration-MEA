# Bad electrode QC, for Hitesh

Branch `qc/bad-electrode-removal`, cut from `origin/main`. Four commits, touching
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

- `ARTIFACT_HZ` stays at 100.0. The first three commits moved it to 50.0; the
  fourth put it back after review, see the end of this note.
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
- **Run against real wells on 27 December, and it passes.** Old (`origin/main`
  `d55714d`) and new (`ca695f4`) `build_report.py` ran on Stuart on the same
  manifests for all 9 dates of `CDKL5T3_June_July2024`, output to a scratch
  folder only. 234 wells, 233 with results, 107 clean and 126 with at least one
  channel above 50 Hz. Channel statistics changed in all 126 and in no clean
  well, and they match an independent recompute from the unit table. All 46
  `nb_*` and `frag_*` columns and `total_spikes` are identical. The artifact
  columns differ only in the 2 wells that have a channel between 50 and
  100 Hz. `analysable` equals 25 or more spiking channels in every well, and no
  well drops below 25 only because of the removal. The HTML builds for all 9
  dates. Commands and counts are in
  `project-docs/electrode-qc-patches_2026-12-27/TEST_RESULT.md` on Roy's Mac.
- Not tested: the `make_report.py` overview and the `mea_reports` project
  builder, which read these tables.

## Two side effects to know about

1. `burst_flag` turns True in 4 of the 234 wells. The existing rule flags burst
   measures when a well has fewer than 10 spiking channels, and that count now
   leaves out the removed electrodes.
2. `bursty_pct` rises in wells with removed electrodes, because no removed
   channel was marked bursty and the denominator shrank.

The third commit only rewords the under-25 flag, which the test showed on 18
clean wells with the words "after electrode removal" although nothing had been
removed there. That wording change came after the test.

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

## After review, 28 December

Hitesh asked for the limit to go back to 100 Hz before merging. At 50 Hz the
report removes many channels in KCNT1 mouse cultures that look like real
activity. The organoid evidence does not argue against that: there the band
from 30 to 100 Hz is almost empty, and in the real-well test only 2 of 5,516
removed channels sat between 50 and 100 Hz, in 2 of 234 wells. The fourth
commit sets `ARTIFACT_HZ` back to 100.0 in `build_report.py` and in the two
report skill files. Everything else in the branch is unchanged. The test
above ran at 50 Hz and was not repeated at 100.
