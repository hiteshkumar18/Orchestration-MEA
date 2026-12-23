# Axonal tracking

Finds the axons of the neurons in a MaxOne or MaxTwo **AxonTracking** recording:
how far each axon reaches, its branches, and how fast signals travel along it.

It starts off. The switch **Offer axonal tracking for dates added by hand** is
under **Settings → Where analyses run** when the cluster is selected. With it on,
the **Dashboard** has an **Axonal tracking** card and the Bench has an **Axonal
tracking** tab. It runs only on dates someone picks, never by itself: watched
projects and the Master Sheet do not use it.

## What a date does

The Bench lists the wells of the date's AxonTracking recordings (reading only the
well lists) and sends **one Slurm job per well**, one well on each cluster computer
at a time (labtower1, labtower2 and BenShalomLabServer). In our tests a MaxTwo well
took up to half an hour (30 wells: 69 minutes on the three computers together) and a
MaxOne well 43 minutes to two hours. Wells with complete results are kept: queueing the
date again sends only the others. One axonal tracking date runs at a time.

Each well's job (`orchestration/axon_lane.py`, which runs `axon_recon.py`):

1. **Reading the recording.** An AxonTracking scan is many short recordings, each
   with other electrodes, and some electrodes in all of them. The recordings are
   read from the NAS, cleaned, and joined on the shared electrodes. Electrodes that
   saturate or carry no signal are left out, and so are recordings shorter than one
   second. A well with less than 10 seconds left has nothing to track, and the page
   says so.
2. **Finding neurons** with Kilosort4 on the shared electrodes, on the graphics
   card. With less than `axon_gpu_free_gb` free it uses the processor, which takes
   longer.
3. **Tracking axons.** Each neuron's average signal is made on every electrode of
   the chip, twice, from separate halves of its spikes. Only electrodes well above
   the noise whose signal is the same in both halves are used, and
   [axon_velocity](https://github.com/alejoe91/axon_velocity) follows the signal
   away from the cell. A branch is kept only when most of its points show the same
   signal at the same time in both halves.

Merging the recordings and tracking use `mea_modules` from Adam Weiner's MEA
repository (commit 0580b91).

## Results

```
<axon_output_dir>/<project>/<date>/<well>/
    neurons.csv         one line per neuron: spikes, position, branches, length, speed
    summary.json        the well's numbers
    all_axons.png       every axon found, on the chip
    units/unit_<n>/     the neuron's picture, signal and branches
    spikes.npz          the spike times Kilosort4 found
    skipped.json        instead of the above: why there was nothing to track
    done.json, run.log  the list of files, and the log
```

About 50 MB per well.

## How to read them

- **Lengths are minimums.** An axon is followed only as far as its signal is above
  the noise. “No axon seen” does not mean the neuron has none.
- **False axons are rare in our check.** With each neuron's spike times shifted, so that no
  real signal is left, no axon was found in 250 neurons on each chip (MaxOne and
  MaxTwo). The check cannot rule out a second neuron that always fires together
  with the first.
- **One neuron's speed and length are approximate.** See the comparison below:
  compare groups of neurons, not single ones.
- **Neurons on the same electrode** may be one neuron that Kilosort4 split.
- **AxonTracking files hold short pieces** around spikes, often about 10 ms, not the
  time in between. A spike next to a join can blur a neuron's average signal. On the
  MaxTwo well below, tracking again without those spikes (4% of all) found 72
  neurons with an axon, and without as many random spikes 77; it found 76 with all of
  them. The median speed and length stayed the same, so these spikes are kept. One of
  the axons lost, on a neuron with 35% of its spikes at joins, may not be real.

## Checked on real recordings (2026-12-22)

| | MaxTwo 250604, run 000011, well003 | MaxOne 230920, run 000024 |
|---|---|---|
| Neurons | 276 | 1,042 |
| With an axon | 76 | 430 |
| Too few spikes to say | 26 | 157 |
| Median speed | 0.44 m/s | 0.41 m/s |
| Time on labtower1 | 13 min | 43 min |

The MaxTwo well on each computer:

| | labtower1 | labtower2 | BenShalomLabServer |
|---|---|---|---|
| Neurons | 276 | 294 | 292 |
| With an axon | 76 | 77 | 74 |
| Median speed (m/s) | 0.44 | 0.47 | 0.44 |
| Median length (µm) | 736 | 748 | 768 |
| Graphics memory used | not measured | 2.4 GB | 2.3 GB |

The well's totals agree. Kilosort4 does not split spikes into neurons in exactly the
same way on different graphics cards: 223 to 232 neurons match between two computers.
Of the matched neurons with an axon on one computer, 88 to 97% have one on the other.
For one matched neuron, the speed typically differs by 16 to 19% and the length by 22 to 27%.

The MaxOne well on each computer:

| | labtower1 | labtower2 | BenShalomLabServer |
|---|---|---|---|
| Neurons | 1,004 | 1,012 | 1,018 |
| With an axon | 423 | 409 | 416 |
| Median speed (m/s) | 0.40 | 0.41 | 0.39 |
| Median length (µm) | 401 | 423 | 392 |
| Time | 43 min | 55 min | 1 h 50 min |

670 to 694 neurons match between two computers; of those with an axon on one, 87 to 90%
have one on the other.

Running a well again on the same computer varies just as much. The MaxOne well, run twice on
labtower1 with the same settings, gave 1,042 and then 1,004 neurons, 430 and 423 with an axon,
0.41 and 0.40 m/s, and 386 and 401 µm. Of the matched neurons with an axon the first time, 89%
had one the second time.

## Settings (job.json)

| Setting | Default | |
|---|---|---|
| `axon_enabled` | false | on the Settings page |
| `axon_output_dir` | `/mnt/Vol20tb2/MEA_Analysis_Axons` | on the Settings page; separate from the other results, outside the recordings and the NAS |
| `axon_root` | `/mnt/mea-cluster/axon` | shared setup: `venv/`, `python/`, `modules/` |
| `axon_nodes` | empty | the computers it may use; empty means every one configured |
| `axon_max_jobs` | 3 | wells on the cluster at once |
| `axon_cpus`, `axon_mem_gb`, `axon_hours` | 10, 32, 12 | what one well's job asks for |
| `axon_gpu_free_gb` | 10 | with less graphics memory free, Kilosort4 uses the processor |
| `axon_subfolder` | `AxonTracking` | the folder of the recordings on the NAS |
