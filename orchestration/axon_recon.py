"""Axon reconstruction of one well of an AxonTracking scan, in resumable stages.

    python axon_recon.py prepare <data.raw.h5> <well> <out> [--jobs 8]
    python axon_recon.py sort <out> [--jobs 8]
    python axon_recon.py recover <out> [--ms-after 2] [--jobs 8]

prepare  every recording of the well is filtered (300 Hz, local median reference) on all its electrodes;
         the electrodes shared by all of them are joined end to end into <out>/joined.
sort     Kilosort4 finds the neurons on the joined recording: <out>/sort/spikes.npz (processor only when no card is visible).
recover  puts each neuron's quieter spikes back on each recording in two halves, averages the signal of each half on all of
         that recording's electrodes, merges them into two whole-array pictures per neuron, and tracks the axon on
         the electrodes and branches both pictures agree on.
A well with nothing to track (almost no signal, no neurons) ends with <out>/skipped.json, saying why, and exit code 10.

The science is mea_modules (Adam Weiner's MEA repository, branch aw-axon-recon-dev, commit 0580b91), installed for every
cluster computer in the axon folder (axon_lane.py); this file only orders the steps. Run by axon_lane.py's cluster jobs.
"""
import argparse
import csv
import json
import logging
import os
import time
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path

for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "1")
os.environ.setdefault("MPLBACKEND", "Agg")

import numpy as np

MIN_SECONDS = 1.0   # recordings shorter than this are left out (some scans hold empty ones)
MIN_TOTAL_SECONDS = 10   # a neuron rarely gives the MIN_SPIKES an axon needs in less
MAX_STUCK = 0.01    # electrodes at an end of the chip's range for more of the time than this are left out
MIN_SHARED = 32     # fewer shared electrodes than this cannot be sorted sensibly
# The rules of an axon, tested on spikes they had not seen (control_final.py).
MIN_SPIKES = 300        # neurons with fewer are not traced
MIN_OVER_NOISE = 3      # signal of an electrode over its noise
MIN_ALIKE = 0.5         # correlation of the waveforms from the two halves of the spikes
MAX_STEP_UM = 60        # an axon's electrodes are joined to the cell by steps of at most this
MIN_ELECTRODES = 30     # the tracer's own minimum
MAX_LATE_MS = 0.2       # largest difference in peak time between the two halves
COLOURS = ("#2b6cb0", "#c05621", "#2f855a", "#6b46c1", "#b83280", "#0f766e", "#a16207")
MIN_CONFIRMED = 0.8     # part of a branch's points that must show the same signal in both halves
# Kilosort4's own words when it finds too few spikes to sort.
NO_SPIKES = ("No spikes detected", "Wall is empty", "required by TruncatedSVD", "should be >= n_clusters")
EXIT_NOTHING = 10       # nothing to track in this well: skipped.json says why
log = logging.getLogger("axon_recon")


class Nothing(Exception):
    """The well holds nothing an axon could be tracked in: an answer, not a failure."""


def write_json(path, data):
    tmp = Path(f"{path}.tmp")
    tmp.write_text(json.dumps(data, indent=1, default=str))
    os.replace(tmp, path)


def stuck_channels(rec, pieces=20, seconds=0.25):
    """Raw channel ids that sit at an end of the chip's 10-bit range over MAX_STUCK of the time (sampled)."""
    n, size = rec.get_num_samples(), int(seconds * rec.get_sampling_frequency())
    at = np.zeros(rec.get_num_channels())
    starts = np.unique(np.linspace(0, max(0, n - size), pieces).astype(int))
    for s in starts:
        x = rec.get_traces(start_frame=int(s), end_frame=int(min(n, s + size)))
        at += ((x <= 1) | (x >= 1022)).mean(0)
    return rec.channel_ids[at / len(starts) > MAX_STUCK]


def filtered(h5, well, name, stuck=()):
    """One recording, stuck electrodes left out, filtered (lazy).

    In float32 from the start: the package filters MaxWell's data as int16, which rounds to 6.3 uV steps and wraps
    round to +-200 mV at the ends of a recording for electrodes near raw 0.
    """
    import spikeinterface.preprocessing as spre
    from mea_modules.io import load_segment
    from mea_modules.preprocessing import preprocess_segment
    rec = load_segment(h5, stream_id=well, rec_name=name)
    if len(stuck):
        rec = rec.remove_channels([c for c in rec.channel_ids if str(c) in set(stuck)])
    return preprocess_segment(spre.astype(rec, "float32"))


def prepare(h5, well, out, jobs):
    from mea_modules.concatenation import concatenate_segments, save_concatenated
    from mea_modules.io import find_common_electrodes, list_segments, load_segment
    out.mkdir(parents=True, exist_ok=True)
    if (out / "prepare.json").exists():
        return log.info("prepare: already done")
    t0 = time.time()
    names = list_segments(h5)["streams"][well]
    seconds = {n: load_segment(h5, stream_id=well, rec_name=n).get_total_duration() for n in names}
    used = [n for n in names if seconds[n] >= MIN_SECONDS]
    if not used:
        raise Nothing("The recordings of this well are empty.")
    total = sum(seconds[n] for n in used)
    if total < MIN_TOTAL_SECONDS:
        raise Nothing(f"Only {total:.1f} seconds of this well's recording can be used; at least {MIN_TOTAL_SECONDS} are needed.")
    common = find_common_electrodes(h5, well, used)
    if common["common_count"] < MIN_SHARED:
        raise Nothing(f"Only {common['common_count']} electrodes are in every recording of this well; at least {MIN_SHARED} are needed.")
    stuck = {n: [str(c) for c in stuck_channels(load_segment(h5, stream_id=well, rec_name=n))] for n in used}
    recs = [filtered(h5, well, n, stuck[n]) for n in used]
    kept = set.intersection(*(set(r.channel_ids.tolist()) for r in recs))
    ids = [e for e in recs[0].channel_ids.tolist() if e in kept]
    if len(ids) < MIN_SHARED:
        raise Nothing(f"Only {len(ids)} of the {common['common_count']} electrodes in every recording work; the others are stuck "
                      f"at an end of the chip's range.")
    joined = concatenate_segments(recs, channel_ids=ids)
    save_concatenated(joined, out / "joined", overwrite=True, n_jobs=jobs, progress_bar=False)
    entries, at = [], 0
    for n, r in zip(used, recs):
        entries.append(dict(rec=n, start_frame=at, end_frame=at + r.get_num_samples(), seconds=round(seconds[n], 2),
                            electrodes=r.get_num_channels(), stuck=stuck[n]))
        at += r.get_num_samples()
    write_json(out / "prepare.json", dict(
        h5=str(h5), well=well, fs=joined.get_sampling_frequency(), segments=entries,
        skipped={n: round(s, 3) for n, s in seconds.items() if n not in used},
        shared_electrodes=common["common_count"], shared_used=len(ids), all_electrodes=common["union_count"],
        seconds_joined=round(at / joined.get_sampling_frequency(), 1), took_s=round(time.time() - t0, 1)))
    log.info("prepare: %d recordings, %d of %d shared electrodes used, %d in all, %.0f s", len(used), len(ids),
             common["common_count"], common["union_count"], time.time() - t0)


def sort(out, jobs):
    from mea_modules.spikesorting import build_kilosort_params, run_sorter
    import spikeinterface.core as si
    from spikeinterface.curation import remove_excess_spikes
    import torch
    if (out / "sort" / "spikes.npz").exists():
        return log.info("sort: already done")
    t0 = time.time()
    if not torch.cuda.is_available():
        torch.set_num_threads(jobs)
    rec = si.load(out / "joined")
    # MEA-Analysis's own Kilosort4 settings. The package's defaults split the first scan into 1,400 neurons on 268 electrodes.
    params = dict(build_kilosort_params(rec, batch_duration_s=2.0, cluster_downsampling=20), max_cluster_subset=None,
                  clear_cache=True, invert_sign=True, dmin=17, nblocks=0, do_correction=False)
    try:
        sorting = run_sorter(rec, out / "sort" / "work", remove_existing=True,
                             job_kwargs=dict(n_jobs=jobs, chunk_duration="1s", progress_bar=False), **params)
    except Exception as e:
        # Kilosort4 stops with an error on a well that is all but silent.
        if any(quiet in str(e) for quiet in NO_SPIKES):
            raise Nothing("Almost no signal in this well.") from e
        raise
    sorting = remove_excess_spikes(sorting, rec).remove_empty_units()
    trains = {int(u): sorting.get_unit_spike_train(u) for u in sorting.unit_ids}
    if not trains:
        raise Nothing("No neurons were found in this well.")
    samples = np.concatenate(list(trains.values()))
    labels = np.concatenate([np.full(len(t), u) for u, t in trains.items()])
    order = np.argsort(samples, kind="stable")
    np.savez(out / "sort" / "spikes.npz", samples=samples[order], labels=labels[order])
    write_json(out / "sort" / "sort.json", dict(sorter="kilosort4", params=params, units=len(trains), spikes=len(samples),
               graphics_card=torch.cuda.is_available(), took_s=round(time.time() - t0, 1)))
    log.info("sort: %d neurons, %d spikes, %.0f s", len(trains), len(samples), time.time() - t0)


def keep_other_paths():
    """axon_velocity 0.1.2 fails on the whole neuron when one path cannot be given a speed (a single point left, or the
    same peak time at every point): skip only that path."""
    from axon_velocity.tracking_classes import GraphAxonTracking as G
    if getattr(G.split_paths, "patched", False):
        return
    split = G.split_paths

    def split_paths(self, *args, **kwargs):
        try:
            return split(self, *args, **kwargs)
        except ValueError as e:
            if not any(known in str(e) for known in ("zero-size array", "all x values are identical")):
                raise
            return []
    split_paths.patched = True
    G.split_paths = split_paths


def repeats(a, b, noise, fs):
    """Electrodes where two pictures of a neuron, made from separate spikes, show the same signal at the same time."""
    x, y = (t - t.mean(1, keepdims=True) for t in (a, b))
    corr = (x * y).sum(1) / np.maximum(np.linalg.norm(x, axis=1) * np.linalg.norm(y, axis=1), 1e-9)
    late = np.abs(a.argmin(1) - b.argmin(1)) / fs * 1000
    loud = np.minimum(np.ptp(a, axis=1), np.ptp(b, axis=1)) > 2 * noise
    return corr, loud & (corr > MIN_ALIKE) & (late <= MAX_LATE_MS + 1e-9)


def trace(a, b, xy, fs):
    """The axon of one neuron from two pictures (electrodes x samples, uV) made from separate halves of its spikes.

    The tracer sees only electrodes well above the noise, alike in both halves and joined to the cell by short steps.
    A branch is kept only if most of its points show the same signal at the same time in both halves.
    Returns (tracer result, branches left out, electrodes the tracer saw); raises NoAxonFound.
    """
    from mea_modules.reconstruction import NoAxonFound, track_unit_axon
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    amp = np.ptp((a + b) / 2, axis=1)
    noise = np.maximum(np.ptp((a - b) / 2, axis=1), 0.1)   # the signal cancels, the noise of the mean picture stays
    if len(xy) > 50:
        near = cKDTree(xy).query(xy, k=9)[1]
        noise = np.maximum(noise, np.median(noise[near], axis=1))   # one electrode's estimate can be small by luck
    corr, same = repeats(a, b, noise, fs)
    idx, keep = np.flatnonzero((amp > MIN_OVER_NOISE * noise) & (corr > MIN_ALIKE)), np.zeros(len(xy), bool)
    if len(idx):
        tree = cKDTree(xy[idx])
        _, part = connected_components(tree.sparse_distance_matrix(tree, MAX_STEP_UM).tocsr(), directed=False)
        keep[idx[part == part[amp[idx].argmax()]]] = True
    if keep.sum() < MIN_ELECTRODES:
        raise NoAxonFound(f"only {keep.sum()} electrodes with a signal that repeats")
    keep_other_paths()
    gtr = track_unit_axon(((a + b) / 2)[keep], xy[keep], fs, upsample=4)
    good = [same[keep][np.asarray(br["channels"], int)].mean() >= MIN_CONFIRMED for br in gtr.branches]
    left_out = [br for br, ok in zip(gtr.branches, good) if not ok]
    gtr.branches = [br for br, ok in zip(gtr.branches, good) if ok]
    return gtr, left_out, keep


def plot_footprint(gtr, xy, amp, path, uid):
    """The neuron's picture around its axon: signal size on every electrode (log scale) with the traced branches on top."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import LogNorm
    paths = [np.asarray(gtr.locations)[np.asarray(b["channels"], int)] for b in gtr.branches]
    points = np.vstack(paths + [xy[[amp.argmax()]]])
    low, high = points.min(0) - 200, points.max(0) + 200
    shown = np.all((xy >= low) & (xy <= high), axis=1)
    w, h = high - low
    scale = 7 / max(w, h)
    fig, ax = plt.subplots(figsize=(w * scale + 2, h * scale + 1.2), dpi=130, layout="constrained")
    size = (17.5 * scale * 72) ** 2
    floor = max(float(np.median(amp)), 0.1)   # most electrodes see no signal: their size is the noise
    m = ax.scatter(*xy[shown].T, c=np.maximum(amp[shown], floor), s=size, marker="s", linewidths=0, cmap="Greys",
                   norm=LogNorm(floor, max(float(amp.max()), 2 * floor)))
    for p, b in zip(paths, gtr.branches):
        ax.plot(*p.T, "-o", ms=3, lw=1.6, label=f"{float(b['velocity']) / 1000:.2f} m/s")
    ax.plot(*xy[amp.argmax()], "*", ms=14, color="crimson", mec="white", label="largest signal")
    ax.set(xlim=(low[0], high[0]), ylim=(high[1], low[1]), aspect="equal", xlabel="x (µm)", ylabel="y (µm)",
           title=f"Neuron {uid}: {len(paths)} branch{'es' if len(paths) != 1 else ''}")
    ax.legend(fontsize=8, loc="best")
    fig.colorbar(m, ax=ax, label="signal, peak to peak (µV)", shrink=0.8)
    fig.savefig(path)
    plt.close(fig)


def positions(sorting, rec):
    """Where each neuron is: its electrode with the largest signal among the shared ones."""
    import spikeinterface.core as si
    an = si.create_sorting_analyzer(sorting, rec, sparse=False, format="memory")
    an.compute({"random_spikes": dict(max_spikes_per_unit=200, seed=0), "templates": {}})
    xy, amp = rec.get_channel_locations(), np.ptp(an.get_extension("templates").get_data(), axis=1)
    return {int(u): xy[a.argmax()] for u, a in zip(an.unit_ids, amp)}


def quiet_halves(samples, labels, units, place, bounds, fs):
    """Two halves of each neuron's quieter spikes as one list of samples and labels (2j and 2j+1 for units[j]).

    In bursts the other neurons' spikes blur the picture. So per recording, only the half of a neuron's spikes with the
    fewest spikes of neurons > 200 um away within 10 ms is used, dealt at random into the two halves.
    """
    rng, ten = np.random.default_rng(0), int(.01 * fs)
    ends = np.array([b[2] for b in bounds])
    ids = np.array(sorted(place))
    xy = np.array([place[u] for u in ids])
    out, names = [], []
    for j, u in enumerate(units):
        t = samples[labels == u]
        away = samples[np.isin(labels, ids[np.linalg.norm(xy - place[u], axis=1) > 200])]
        others = np.searchsorted(away, t + ten, side="right") - np.searchsorted(away, t - ten)
        seg = np.searchsorted(ends, t, side="right")
        for g in np.unique(seg):
            w = np.flatnonzero(seg == g)
            w = rng.permutation(w[np.lexsort((rng.random(len(w)), others[w]))][:max(2, len(w) // 2)])
            for h in range(2):
                out.append(t[w[h::2]])
                names.append(np.full(len(out[-1]), 2 * j + h))
    out, names = np.concatenate(out), np.concatenate(names)
    order = np.argsort(out, kind="stable")
    return out[order], names[order]


def plot_well(axons, xy, path):
    """Every axon of the well: one colour per neuron, a dot where its signal is largest."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection
    low, high = xy.min(0) - 40, xy.max(0) + [40, 150]   # room for the scale under the chip
    w, h = high - low
    fig = plt.figure(figsize=(12, 12 * h / w), dpi=150)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.add_patch(plt.Rectangle(xy.min(0), *np.ptp(xy, axis=0), fc="#fbfbfa", ec="#d9d9d4", lw=1))
    for (_, paths, peak), c in zip(axons, (COLOURS[i % len(COLOURS)] for i in range(len(axons)))):
        ax.add_collection(LineCollection(paths, colors=c, linewidths=1.6, capstyle="round", joinstyle="round"))
        ax.plot(*peak, "o", ms=5, color=c, mec="white", mew=.6)
    bar = 500 if w > 2500 else 200
    x, y = xy[:, 0].max() - bar, xy[:, 1].max() + 50
    ax.plot([x, x + bar], [y, y], color="#333", lw=3, solid_capstyle="butt")
    ax.text(x - 25, y, f"{bar} µm", ha="right", va="center", color="#333", fontsize=14)
    ax.set(xlim=(low[0], high[0]), ylim=(high[1], low[1]), aspect="equal")
    ax.axis("off")
    fig.savefig(path, facecolor="white")
    plt.close(fig)


_WELL = None   # the merged pictures, shared with the forked workers


def track(args):
    """One neuron: track, save geometry and figures. Returns (table row, its axon for the well's picture or None)."""
    from mea_modules.morphometrics import unit_morphometrics_from_npz
    from mea_modules.reconstruction import (NoAxonFound, export_reconstruction_geometry, plot_unit_reconstruction, save_no_axon,
                                            save_reconstruction)
    j, folder = args
    uid = _WELL["unit_ids"][j]
    out = folder / "units" / f"unit_{uid}"
    row = dict(unit=uid, status="", branches=0)
    try:
        mean, diff = _WELL["mean"][j], _WELL["diff"][j]
        ok = np.isfinite(diff).all(1)
        if not ok.any():
            return dict(row, status="too few spikes"), None
        mean, diff, xy, fs = mean[ok].astype(float), diff[ok].astype(float), _WELL["xy"][ok], _WELL["fs"]
        amp = np.ptp(mean, axis=1)
        row.update(electrodes=len(xy), peak_to_peak_uv=round(float(amp.max()), 1),
                   x_um=round(float(xy[amp.argmax(), 0]), 1), y_um=round(float(xy[amp.argmax(), 1]), 1))
        try:
            gtr, left_out, keep = trace(mean + diff, mean - diff, xy, fs)
        except NoAxonFound as e:
            save_no_axon(out, uid, e)
            return dict(row, status="no axon", note=str(e)), None
        row.update(axon_electrodes=int(keep.sum()), left_out=len(left_out))
        if not gtr.branches:
            save_no_axon(out, uid, NoAxonFound("no branch is the same in both halves of the spikes"))
            return dict(row, status="no axon", note="no branch is the same in both halves of the spikes"), None
        save_reconstruction(gtr, out, uid)
        (out / "gtr.pkl").unlink()   # ~10 MB per neuron; the geometry below holds the result
        export_reconstruction_geometry(gtr, out, uid)
        m = unit_morphometrics_from_npz(out)
        v = [float(b["velocity"]) / 1000 for b in gtr.branches]   # um/ms = mm/s -> m/s
        row.update(status="axon", branches=len(gtr.branches),
                   longest_branch_um=round(m["longest_branch_um"], 1), total_length_um=round(m["total_axon_length_um"], 1),
                   velocity_m_s=round(float(np.median(v)), 3),
                   r2=round(float(np.median([b["r2"] for b in gtr.branches])), 3))
        plot_footprint(gtr, xy, amp, out / "footprint.png", uid)
        plot_unit_reconstruction(gtr, out / "details.png", uid, dpi=90)
        at = np.asarray(gtr.locations)
        return row, (uid, [at[np.asarray(b["channels"], int)] for b in gtr.branches], xy[amp.argmax()])
    except Exception as e:
        log.exception("unit %s", uid)
        return dict(row, status="error", note=f"{type(e).__name__}: {e}"), None


def recover(out, jobs, ms_after):
    global _WELL
    import spikeinterface.core as si
    from mea_modules.registration import register_sorting_to_segment, registration_summary, segment_bounds_from_manifest
    from mea_modules.templates import merge_segment_templates
    t0 = time.time()
    si.set_global_job_kwargs(n_jobs=jobs, chunk_duration="1s", progress_bar=False)
    info = json.loads((out / "prepare.json").read_text())
    folder = out / "axons"
    folder.mkdir(parents=True, exist_ok=True)
    s = np.load(out / "sort" / "spikes.npz")
    sorting = si.NumpySorting.from_samples_and_labels([s["samples"]], [s["labels"]], info["fs"])
    bounds = segment_bounds_from_manifest(info)
    placed = registration_summary(sorting, bounds)
    counts = {int(u): int(n) for u, n in sorting.count_num_spikes_per_unit().items()}
    units = [u for u in sorted(counts) if counts[u] >= MIN_SPIKES]
    if not units:
        raise Nothing(f"No neuron has the {MIN_SPIKES} spikes needed to track an axon.")
    if not (folder / "merge_manifest.json").exists():
        place = positions(sorting, si.load(out / "joined"))
        halves = si.NumpySorting.from_samples_and_labels(
            *([x] for x in quiet_halves(s["samples"], s["labels"], units, place, bounds, info["fs"])), info["fs"])
        dirs = []
        for (name, start, end), seg in zip(bounds, info["segments"]):
            rec = filtered(info["h5"], info["well"], name, seg["stuck"])
            d = folder / "per-recording" / name
            si.create_sorting_analyzer(register_sorting_to_segment(halves, start, end), rec, sparse=False,
                                       format="binary_folder", folder=d, overwrite=True, return_in_uV=True)
            dirs.append(d)
        m = merge_segment_templates(dirs, well=info["well"], ms_after=ms_after)
        assert [int(u) for u in m["unit_ids"]] == list(range(2 * len(units)))
        a, b = m["templates"][::2], m["templates"][1::2]
        np.save(folder / "mean.npy", ((a + b) / 2).astype("float32"))
        np.save(folder / "half_difference.npy", ((a - b) / 2).astype("float32"))
        np.save(folder / "electrodes_xy.npy", m["channel_locations_xy"])
        write_json(folder / "unit_ids.json", [str(u) for u in units])
        write_json(folder / "merge_manifest.json", {k: v for k, v in m.items()
                   if k not in ("templates", "contributing_weight", "channel_locations_xy", "unit_ids", "channel_ids")})
        del m, a, b
    t_merge = time.time() - t0
    _WELL = dict(unit_ids=json.loads((folder / "unit_ids.json").read_text()), fs=info["fs"],
                 mean=np.load(folder / "mean.npy", mmap_mode="r"), diff=np.load(folder / "half_difference.npy", mmap_mode="r"),
                 xy=np.load(folder / "electrodes_xy.npy"))
    with ProcessPoolExecutor(jobs, mp_context=get_context("fork")) as pool:
        done = list(pool.map(track, [(j, folder) for j in range(len(_WELL["unit_ids"]))]))
    rows = [dict(r, spikes=counts[int(r["unit"])]) for r, _ in done]
    axons = [axon for _, axon in done if axon]
    rows += [dict(unit=str(u), status="too few spikes", spikes=n, branches=0) for u, n in sorted(counts.items())
             if n < MIN_SPIKES]
    fields = ["unit", "status", "spikes", "peak_to_peak_uv", "electrodes", "x_um", "y_um", "axon_electrodes", "branches", "left_out",
              "longest_branch_um", "total_length_um", "velocity_m_s", "r2", "note"]
    with open(folder / "neurons.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fields, restval="")
        w.writeheader()
        w.writerows(rows)
    if axons:
        plot_well(axons, _WELL["xy"], folder / "all_axons.png")
    states = [r["status"] for r in rows]
    found = [r for r in rows if r["status"] == "axon"]
    middle = lambda k: float(np.median([r[k] for r in found])) if found else None
    summary = dict(well=info["well"], h5=info["h5"], sorter="kilosort4", ms_after=ms_after, neurons=len(rows),
                   with_axon=states.count("axon"), no_axon=states.count("no axon"), too_few_spikes=states.count("too few spikes"),
                   errors=states.count("error"),
                   median_velocity_m_s=middle("velocity_m_s"), median_length_um=middle("total_length_um"),
                   spikes_unplaced=placed["n_spikes_unplaced"], merge_s=round(t_merge, 1), took_s=round(time.time() - t0, 1))
    write_json(folder / "summary.json", summary)
    log.info("recover: %s", json.dumps(summary))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("mea_modules").setLevel(logging.WARNING)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="stage", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("h5", type=Path)
    p.add_argument("well")
    p.add_argument("out", type=Path)
    k = sub.add_parser("sort")
    k.add_argument("out", type=Path)
    r = sub.add_parser("recover")
    r.add_argument("out", type=Path)
    r.add_argument("--ms-after", type=float, default=2.0)
    for q in (p, k, r):
        q.add_argument("--jobs", type=int, default=8)
    a = ap.parse_args()
    if (a.out / "skipped.json").exists():
        raise SystemExit(EXIT_NOTHING)
    try:
        if a.stage == "prepare":
            prepare(a.h5, a.well, a.out, a.jobs)
        elif a.stage == "sort":
            sort(a.out, a.jobs)
        else:
            recover(a.out, a.jobs, a.ms_after)
    except Nothing as e:
        a.out.mkdir(parents=True, exist_ok=True)
        write_json(a.out / "skipped.json", {"reason": str(e)})
        log.info("nothing to track: %s", e)
        raise SystemExit(EXIT_NOTHING)
