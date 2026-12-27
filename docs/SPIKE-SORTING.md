# Spike sorting with a choice of sorter

Sorts the **Network** recordings of the dates you pick into single neurons, with
**Kilosort**, with **Lupin**, or with both to compare them. Everything except finding
the neurons is MEA-Analysis's own step, unchanged.

It starts off. The switch **Offer a choice of spike sorter for dates added by hand** is
under **Settings → Where analyses run** when the cluster is selected. With it on, **Add
recordings** asks which sorter to use, and the Bench has a **Spike sorting** tab. It runs
only on dates someone picks, never by itself: watched projects and the Master Sheet
do not use it, and the first choice on that page leaves everything as Settings says.

## What a date does

The Bench sends **one Slurm job per well and sorter**, one well on each cluster computer
at a time (labtower1, labtower2 and BenShalomLabServer). Wells with complete results are
kept: queueing the date again sends only the others, and those made with another
double-count limit. The Activity scan is not run.

Each well's job (`orchestration/sorter_lane.py`, which runs `sort_well.py`):

1. **Cleaning the recording.** It is copied from the NAS to the computer's fast disk and
   cleaned.
2. **Finding neurons.** Kilosort4 uses the graphics card and waits until enough of its
   memory is free. A very busy well can need more than a 12 GB card has: it then goes to
   another computer by itself. Lupin (from
   [SpikeInterface](https://github.com/SpikeInterface/spikeinterface) 0.106.1) uses the
   processor only.
3. **Measuring each neuron.**
4. **Quality check, bursts and pictures.** The lab's rules, the same for both sorters:
   present in at least 75% of the recording, contamination at most 0.15, at least 0.05
   spikes per second, an amplitude of at least 20 µV, and no duplicates. Lupin has one
   more rule, **Repeats a neuron next to it** (below).

## Results

```
<sorting_output_dir>/<Kilosort or Lupin>/<project>/<date>/<chip>/<assay>/<run>/<well>/
    metrics_curated.xlsx      the neurons that passed the quality check
    rejection_log.xlsx        the others, each with the reason
    qm_unfiltered.xlsx        the measurements of all of them
    raster_burst_plot*        the spikes and bursts
    waveforms_grid.pdf        the shape of each neuron's spike
    network_results.json      the bursts
    spikes.npz                the spike times of the neurons that passed
    summary.json              the numbers the comparison shows
    skipped.json              instead of the above: the sorter found no neurons
    done.json, run.log        the list of files, and the log
```

One sorter's results never replace the other's or the standard analysis's.

## Which one is better

**Lupin finds more real neurons.** We added 480 neurons whose spike times we know to six
real full wells from six projects, 80 to each, and counted those that were found and
passed the lab's rules (without the repeat rule):

| | Found and kept |
|---|---|
| Lupin | 320 (67%) |
| Kilosort, spikes counted twice removed | 158 (33%) |
| Kilosort | 130 (27%) |

In fully made-up recordings, where every neuron is known, about as many of the kept units
are wrong: 7.5% (small wells) and 9.5% (a full well) with Lupin, 6.6% and 6.8% with
Kilosort.

**65 real wells with both sorters (2026-12-24)**, on the three computers. Here nobody
knows the true number of neurons: this shows how the results differ, not which is right.

| Date | Wells | Kilosort found / kept | Lupin found / kept | In common |
|---|---|---|---|---|
| 240430 (KCNT1_T4_C1_04122024) | 41 | 22,964 / 16,864 | 54,204 / 35,231 | 8,613 |
| 231207 | 6 | 558 / 289 | 1,208 / 466 | 142 |
| 240112 | 6 | 407 / 161 | 791 / 243 | 62 |
| 240208 (CDKL5_Organoids_T3_02012024) | 12 | 362 / 140 | 617 / 166 | 66 |
| **All** | **65** | **24,291 / 17,454** | **56,820 / 36,106** | **8,883** |

- Lupin kept more neurons in 58 wells, Kilosort in 4, and 3 were equal.
- Lupin's neurons are smaller: on 240430 the median well's typical amplitude is 107 µV,
  Kilosort's 183 µV.
- “In common” means that at least half of the two neurons' spikes are the same. Only about
  half of Kilosort's neurons have such a match.
- Burst numbers depend on the sorter (240430, median well: 81 bursts a minute with Lupin, 63
  with Kilosort; why, see below). **Never compare a date sorted with one to a date sorted with the other.**

**14 MaxOne recordings (2026-12-26)**, CDKL5-R59X_MaxOnePlus_T1_05202025_PS:

| Date | Recordings | Kilosort found / kept | Lupin found / kept | In common |
|---|---|---|---|---|
| 250523 (no stimulation) | 4 | 1,409 / 679 | 1,271 / 913 | 544 |
| 250620 (most with light stimulation) | 10 | 7,355 / 706 | 10,699 / 652 | 264 |

- Without stimulation the picture is the same as on MaxTwo: Lupin keeps more.
- **With stimulation, do not trust either sorter as it is.** Both list around a thousand units and
  the quality check turns away more than nine in ten. The two baseline recordings of that date
  are like 250523. The stimulation would have to be cut out before sorting; nothing here does that.

**Time to find the neurons**, one well: on 240430 typically 8 minutes with Kilosort (at
most 18) and 24 with Lupin (1 minute in the quietest wells, at most 45 on the towers and 92
on BenShalomLabServer). In the small organoid wells both take under 4 minutes, Lupin less.
Lupin's time grows with the number of spikes, and it leaves the graphics card free.

**Kilosort misses many spikes during network bursts in busy wells.** In the six full wells
with added neurons, bursts were taken from plain threshold crossings, so from neither sorter.
The table says how much more there is in bursts than in the median 50 ms, and how many
of the true spikes were found, for the added neurons each sorter recognised:

| Well | Threshold crossings | Kilosort's spikes | Lupin's spikes | Kilosort: true spikes found in bursts (calm) | Lupin: in bursts (calm) |
|---|---|---|---|---|---|
| KCNT1 240430 | 11.2× | 1.6× | 8.2× | 60% (99%) | 80% (98%) |
| SYNGAP1_SCN2ATherapy | 21.7× | 15.5× | 47.6× | 59% (93%) | 89% (90%) |
| SPTAN1_2 | 11.8× | 4.4× | 8.3× | 85% (97%) | 92% (94%) |
| CDKL5-R59X_WT_GentleMacs | 4.0× | 2.7× | 4.3× | 88% (98%) | 94% (98%) |
| CX138 | 7.2× | 6.2× | 30.0× | 96% (99%) | 98% (100%) |
| CX118 | 9.2× | 11.2× | 31.2× | 97% (100%) | 98% (99%) |

In a busy well Kilosort's picture of the spikes can even show gaps where the bursts are.
Lupin follows the bursts better, but there 1 to 16% of the spikes it gives an added neuron
are not that neuron's (Kilosort 2 to 42%). The two sorters recognised different neurons, so the last two columns are not a
strict pair. The bench's usual analysis is spike detection without a sorter, so this does not touch it.

## Two double-count checks

**Lupin: Repeats a neuron next to it.** Lupin often lists a strong neuron a second time, as
a small extra unit on the same electrode with some of the same spikes. MEA-Analysis's own duplicate
rule asks for more than 90% shared spikes and misses these. Before this rule, 15% of the
units Lupin kept had more than half of their spikes in a neighbour's; Kilosort's, 2.5%.

A Lupin unit is now turned away when more than half of its spikes come within 0.5 ms of
those of one neuron at most 60 µm away that has more spikes, after taking off what chance
and shared bursts explain.

- On the 65 wells it turned away 5,803 units: Lupin kept 36,106, and 41,780 in a run without it.
- On the six full wells with added neurons it cost 1 of the 320 known neurons that were kept.
- On 17 recordings where every neuron is known it turned away 6 of 2,020 units, and cost 2
  of 954 known neurons.
- It is not used for Kilosort, where in one full well it would have cost 7 of 40 known neurons.

**Kilosort: Remove spikes Kilosort counted twice.** Kilosort sometimes counts one spike
twice, which looks like contamination, and good neurons are turned away. This switch
in Settings counts a neuron's spikes less than 0.3 ms apart once. On the recordings
where every neuron is known it kept 445 good neurons instead of 386, with 6.2% wrong
units instead of 6.6%. On real wells sorted with and without it (2026-12-26):

| Date | Wells | Kept without | Kept with |
|---|---|---|---|
| 240430 | 41 | 16,864 | 17,868 (+6%) |
| 231207 and 240208 | 17 | 426 | 434 |

On 240430 more neurons were kept in 36 wells and fewer in 4; in the quiet wells the
difference is no larger than between two runs. **We suggest turning it on when Kilosort is
used.** It starts off, and holds only for this choice of sorter: the
standard analysis is not changed.

## Good to know

- **Two runs are never exactly the same.** On the six small wells of 240112, run twice, Kilosort
  kept from 2 fewer to 9 more, Lupin from 4 fewer to 3 more. About 9 in 10 of the neurons Lupin
  kept were the same ones.
- **Lupin's memory.** Comparing spikes with neurons needs memory for every neuron and worker. A
  recording with over a thousand candidate neurons did not fit a job's 32 GB, so Lupin
  now uses as many workers as fit (`run.log` says how many). That only makes it slower: up to 49
  minutes for the busiest MaxOne recording.
- **Flat moments.** Light stimulation leaves almost the whole array flat for moments. Lupin sets its
  spike thresholds on five random pieces of the recording, and flat ones made them too low, or
  zero, which stopped it. It now measures only pieces that hold a signal. In 60 moments
  checked in each of the 69 wells without stimulation above, there were none.
- **Many kept units hold only part of a neuron's spikes**: in the recordings where every
  neuron is known, 45% of Lupin's and 41% of Kilosort's. They are not counted as wrong above.
  The bigger the spikes, the fewer: above 60 µV, 11% of Lupin's and 22% of Kilosort's.
- **Units of 20 to 35 µV are the least certain**, with either sorter: 13% are wrong and
  more than half hold only part of a neuron's spikes.
- **Our known neurons were added to real recordings**: real spike shapes, but not proof
  from a second measurement of the same cells.

## Settings (job.json)

| Setting | Default | |
|---|---|---|
| `sorting_enabled` | false | on the Settings page |
| `sorting_output_dir` | `/mnt/MaxwellData_Backup/MEA_Analysis_Sorting` | on the Settings page; separate from the other results, outside the recordings and the NAS |
| `kilosort_dup_fix_ms` | 0 (off) | on the Settings page (the switch sets 0.3) |
| `lupin_repeat_share` | 0.5 | the part of its spikes a Lupin unit may share with a neighbour; 0 is off |
| `lupin_root` | `/mnt/mea-cluster/lupin` | shared software: `venv/`, `python/`, `extra/` |
| `sorting_nodes` | empty | the computers it may use; empty means every one configured |
| `sorting_max_jobs` | 3 | wells on the cluster at once, for each sorter |
| `sorting_cpus`, `sorting_mem_gb`, `sorting_hours` | 8, 32, 6 | what one well's job asks for |
| `sorting_gpu_free_gb`, `sorting_gpu_wait_minutes` | 14, 120 | the graphics memory Kilosort waits for (90% of a smaller card's), and for how long |
