# Bad electrode removal as standing QC

Written 27 December 2026 from 173,289 channels across 300 randomly sampled
Network wells of the organoid projects, read from each well's `unit_stats.csv`
under `/mnt/MaxwellData_Backup/MEA_Analysis`.

## The threshold sits in a real gap, so its exact value hardly matters

Per-channel mean rate over the whole recording, log spaced:

| Rate band | Channels |
|---|---|
| 1.8 to 3.2 Hz | 6,733 |
| 3.2 to 5.6 Hz | 6,750 |
| 5.6 to 10 Hz | 3,273 |
| 10 to 17.8 Hz | 1,173 |
| 17.8 to 31.6 Hz | 294 |
| **31.6 to 56 Hz** | **83** |
| **56 to 100 Hz** | **76** |
| 100 to 178 Hz | 2,581 |
| 178 to 316 Hz | 1,091 |
| above 1000 Hz | about 9,600 |

The biological population peaks near 3 to 5 Hz and dies away through 30 Hz.
Between 30 and 100 Hz there are 159 channels in the entire sample, 0.09 per
cent. Above 100 Hz a second population appears, and most of it sits above
1000 Hz, which is 390,000 spikes on one electrode in five minutes. That is not
a neuron, a cluster of neurons, or anything biological.

Because the two populations are separated by an empty band, the threshold can
sit anywhere from about 30 to 100 Hz and give the same answer:

| Threshold | Median channels cut | Median clean left | Wells flagged | Of those, keep >= 25 clean |
|---|---|---|---|---|
| 5 Hz | 25 | 554 | 241 | 226 |
| 10 Hz | 13 | 567 | 222 | 208 |
| 20 Hz | 6 | 568 | 219 | 205 |
| 30 Hz | 5 | 568 | 218 | 204 |
| **50 Hz** | **5** | **569** | **218** | **204** |
| 100 Hz | 5 | 569 | 217 | 203 |

Moving from 100 Hz to 50 Hz changes the verdict on one well in three hundred.
Moving to 10 Hz cuts thirteen channels instead of five and starts removing the
10 to 30 Hz band, which on a multi-unit electrode is several ordinary neurons
summed, not noise. **Recommendation: 50 Hz.** It is safely below the artifact
population, safely above anything biological, and the choice is robust.

## Where the removal has to happen, and why not only in the report

`build_report.py` reads `unit_stats.csv` for the channel statistics but takes
the burst measures straight from `network_results.json`, which the analysis
wrote earlier:

```python
nb  = res["network_bursts"]["metrics"]
row["nb_rate_per_min"] = 60.0 * (nb.get("burst_rate_hz") or 0.0)
```

So excluding electrodes at report time repairs `spiking_channels`,
`total_spikes`, `fr_median_hz`, `artifact_spike_pct` and the QC verdict, and it
leaves `nb_rate_per_min`, `nb_burst_duration_s_mean` and
`nb_participation_fraction_mean` exactly as contaminated as before. Network
burst detection uses the population rate across channels, and a single 1300 Hz
electrode dominates that trace on its own.

That means two changes, not one.

**1. In the analysis, before burst detection.** Compute the excluded set from
the per-channel rates and drop those channels from the population rate and from
the participation denominator. This is the change that matters, and it needs
the affected wells re-analysed. `build_report.py` already reads a
`bad_channels.json` per well.

The lab repository already writes that file. `BenShalomLab/MEA-Analysis` has
detected bad channels in `mea_preprocessing.py` and written `bad_channels.json`
since commit `b948506` of 8 September 2026, and `mea_sorting.py` carries a
last-resort 100 Hz filter for detection-only runs. Stuart does not run that
code. On 27 December it was running `hiteshkumar18/MEA-Analysis` at `b782cd7`,
a lineage that forked before `b948506` and never writes the file, which is why
the `bad_channels` column is empty in every table. So the analysis-side fix may
be a merge of the two lineages rather than new code. That is open decision 4 in
`Nextflow_Line_Workflow_Plan.md`, which pipeline code the cluster runs.

**2. In the report, as a cross-check.** Keep the flag, but report it as
"n channels excluded" rather than condemning the well, and compute the channel
statistics on the surviving set.

## The report-side change

In `orchestration/report/build_report.py`:

```python
ARTIFACT_HZ = 50.0        # was 100.0; see Electrode_QC_Proposal_2026-12-27.md
MIN_CLEAN_CHANNELS = 25   # below this there is too little left to analyse
```

and where the row is built, replace the present behaviour

```python
us["artifact"] = us["mean_firing_rate_hz"] > ARTIFACT_HZ
spiking = us[us["spikes"] > 0]
```

with a surviving set, so every channel statistic is computed on it:

```python
us["artifact"] = us["mean_firing_rate_hz"] > ARTIFACT_HZ
keep = us[~us["artifact"]]
spiking = keep[keep["spikes"] > 0]
row["excluded_channels"] = int(us["artifact"].sum())
row["clean_channels"] = int(len(keep))
row["analysable"] = len(keep) >= MIN_CLEAN_CHANNELS
```

`artifact_dominated` then stops being a verdict on the well and becomes a note
that the raw spike count was dominated by electrodes now removed.

## What it recovers

Of 820 artifact dominated Network recordings in the organoid corpus, the median
has 105 active channels of which 4 are above threshold, and those 4 carry 97.5
per cent of the spikes. Dropping them leaves 93 channels. 532 of the 820 keep at
least 25 clean channels, counting only channels that spike (counting silent
rows of `unit_stats.csv` as well would give 654, which is not the floor the
code uses), and 400 of them have under 5 per cent of channels bad
and keep 315.

For comparison, recordings that pass today have a median of 140 active channels
and a tenth percentile of 14, so a 25 channel floor is stricter than what
currently gets through at the bottom end.

## Caution about timing

Nineteen dates are queued through this pipeline as of this evening. Changing
`build_report.py` while they run would mean one corpus analysed two ways. Apply
after the queue drains, then rebuild the reports, which does not need the
recordings again. The analysis-side change does need re-analysis, so it should
be planned as its own pass.

## Decision after review, 28 December

The limit stays at 100 Hz. The recommendation of 50 Hz above holds for the
organoid recordings it was measured on, where either value gives the same
answer. KCNT1 mouse cultures have channels between 50 and 100 Hz that look
like real activity, and one limit has to serve every culture type.
