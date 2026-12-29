# MEA Bench — user guide

**For lab members who want their MEA recordings analysed and turned into
reports.** No programming needed: you will copy a few commands once, then do
everything else by clicking in a web page.

What this tool does:

1. You choose which recording dates to analyse (or let it pick up new ones automatically).
2. It analyses every well — the **Network analysis** (spikes and network bursts) and the
   **Activity scan** (whole-chip activity maps) — on the lab's analysis computer.
3. You ask an AI assistant to write a **report** for the dates you care about.

Your raw recordings are **only ever read**, never changed or moved.

> **Most lab members need no setup at all.** The lab runs one shared control
> page for everyone. Open **http://benshalom-labtower1:8000** in your browser
> (on the university network or VPN), sign in with your name and email, and go
> straight to [Part 4](#part-4--analyse-recordings). Part 1 is only for running
> a separate copy of your own.

---

## Contents

- [Before you start](#before-you-start)
- [Part 1 — One-time setup (about 45 minutes)](#part-1--one-time-setup-about-45-minutes)
- [Part 2 — Open the control page](#part-2--open-the-control-page)
- [Part 3 — First-time settings](#part-3--first-time-settings)
- [Part 4 — Analyse recordings](#part-4--analyse-recordings)
- [Part 5 — Follow progress](#part-5--follow-progress)
- [Part 5b — The Dashboard](#part-5b--the-dashboard)
- [Part 5c — The Master Sheet tab](#part-5c--the-master-sheet-tab)
- [Part 6 — Get a report from an AI](#part-6--get-a-report-from-an-ai)
- [Part 7 — Everyday tasks](#part-7--everyday-tasks)
- [Rules for sharing the computer](#rules-for-sharing-the-computer)
- [Troubleshooting](#troubleshooting)
- [Words used in this guide](#words-used-in-this-guide)

---

## Before you start

You need:

| What | Where to get it |
|---|---|
| An account on the lab's analysis computer (**benshalom-labtower1**) — a user name and password | The lab's computer administrator |
| Access to the two code repositories on GitHub: **Orchestration-MEA** and **MEA-Analysis** | Ask Hitesh to give your GitHub account access |
| Your own **port number** between 8001 and 8099 (any number nobody else uses) | Pick one and tell the lab, e.g. 8012 |
| Where your recordings are (the project folder on the lab NAS) | Your supervisor |

**How to type the commands in this guide.** Each grey box is one or more
commands. Copy it, paste it into the terminal window, press **Enter**, and wait
until the terminal is ready again (you see the prompt, ending in `$`). Replace
anything in `<angle brackets>` — including the brackets — with your own value,
e.g. `<your-name>` → `maria`.

**Open a terminal on your own computer**

- **Mac:** open **Terminal** (Applications → Utilities → Terminal).
- **Windows 10/11:** open **PowerShell** (Start menu → type *PowerShell* → open it).

---

## Part 1 — One-time setup (about 45 minutes)

You do this once. It installs your own copy of the tool on the analysis computer.

### 1.1 Log in to the analysis computer

In the terminal on your computer:

```bash
ssh <your-user>@benshalom-labtower1
```

The first time, it asks *"Are you sure you want to continue connecting?"* —
type `yes`. Then type your password (nothing appears while you type; that is
normal) and press **Enter**. You are now typing on the analysis computer.

> If `benshalom-labtower1` is not found, ask the administrator for its full
> address and use that instead. You may need to be on the university network
> or VPN.

### 1.2 Make your workspace folder

```bash
mkdir -p /mnt/Vol20tb1/user_workspaces/<your-name>
cd /mnt/Vol20tb1/user_workspaces/<your-name>
```

### 1.3 Download (clone) the two repositories

```bash
git clone https://github.com/hiteshkumar18/MEA-Analysis.git
git clone https://github.com/hiteshkumar18/Orchestration-MEA.git
```

If it asks for a GitHub user name and password: use your GitHub user name, and
as the password a **personal access token** (GitHub → Settings → Developer
settings → Personal access tokens). If you are unsure, ask Hitesh.

Both folders must sit side by side in your workspace:

```
/mnt/Vol20tb1/user_workspaces/<your-name>/
    MEA-Analysis/
    Orchestration-MEA/
```

### 1.4 Install the analysis software (about 30 minutes)

```bash
cd /mnt/Vol20tb1/user_workspaces/<your-name>/MEA-Analysis
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

This downloads several gigabytes. Wait until the prompt comes back. A last line
like `Successfully installed …` means it worked.

### 1.5 Set up the orchestrator

```bash
cd /mnt/Vol20tb1/user_workspaces/<your-name>/Orchestration-MEA
./setup.sh
```

It finds the analysis software from step 1.4 and adds two small pieces to it.
Near the end you should see:

```
Driver option contract: OK
pipeline interpreter: … — OK
```

### 1.6 Set your port number

Replace `<your-port>` with your number (e.g. 8012):

```bash
sed -i 's/^UI_PORT=.*/UI_PORT=<your-port>/' config.env
grep UI_PORT config.env
```

The second command should print `UI_PORT=<your-port>`.

### 1.7 Start it so it keeps running

```bash
loginctl enable-linger $USER
systemd-run --user --unit=mea-ui --working-directory=$PWD --property=Restart=on-failure ./run.sh
```

It answers `Running as unit: mea-ui.service`. The tool now runs in the
background and **keeps running after you log out** — you do not need to keep
this window open. Check it any time with:

```bash
systemctl --user status mea-ui
```

`Active: active (running)` means all is well. Type `q` to leave that screen.

You can now type `exit` to log out of the analysis computer. Setup is done.

---

## Part 2 — Open the control page

### The lab's shared page (most people)

Open **http://benshalom-labtower1:8000** in your browser. If that name is not
found, use the computer's address instead: **http://10.157.209.11:8000**. You
need to be on the university network or VPN.

**Sign in** with your **name** and **email address**. There is no password: your
name is shown on every analysis you start, so everyone can see whose analysis
is whose. Use the same email each time — it is what identifies you. Your
browser stays signed in for 30 days; **Sign out** is at the top right, next to
your name.

Everyone uses the same page and the same queue. You can add dates while other
people's analyses are running; yours wait their turn and start automatically.

### Your own copy (only if you set one up in Part 1)

Your own copy is not open to the network; you reach it through an **SSH
tunnel** — a private connection from your computer.

**Each time you want to use it:**

1. Open a terminal on your computer (Mac: Terminal; Windows: PowerShell) and type:

   ```bash
   ssh -N -L <your-port>:127.0.0.1:<your-port> <your-user>@benshalom-labtower1
   ```

   Enter your password. **Nothing else appears — that is correct.** Leave this
   window open while you use the page.

2. In your web browser (Chrome, Safari, Edge, Firefox) go to:

   ```
   http://localhost:<your-port>
   ```

The six tabs are **Dashboard**, **Progress**, **Add recordings**, **Reports**,
**Master Sheet** and **Settings**.

When you are done, close the browser tab and close the terminal window (or
press **Ctrl + C** in it). The analyses keep running on the analysis computer.

---

## Part 3 — First-time settings

Open the **Settings** tab.

**Watched projects**

One MEA Bench watches several projects at once — for example the two or three
projects recording in the same month — with one queue for all of them. The
list shows every watched project, its folder, who added it, and what is
happening in it (dates found, waiting, in line, analysing, done, needing
attention). The Dashboard shows the same list.

To add yours, under **Watch another project** paste or **Choose** your project
folder on the NAS and press **Check**. The right folder is the one whose
folders are the recording dates (like `260818`), which on the NAS is the
*inner* of the two folders with your project's name:
`…/BenShalomLab/<project>/<project>`. If you picked the lab folder, the outer
project folder or a date folder by mistake, the page says so and offers the
right folder — press **Watch this one**. Project folders are only ever read.

Anyone signed in can add a project. Each project's dates are credited to the
person who added it. **Pause** stops picking up a project's new dates;
**Remove** takes it off the list. Neither deletes anything, and neither stops
dates already in line or analysing. Pausing or removing someone else's project
asks first, and is recorded under your name in **Who did what**. You can add,
pause and remove projects while analyses are running.

**Where results go**

| Setting | What to put |
|---|---|
| **Results go to** | A folder for your results, on the large analysis disk — for example `/mnt/Vol20tb2/<your-name>_mea_analysis/spike_detection`. It is created if it does not exist. Each project gets its own folder inside it. **Never** choose a folder inside a project's recordings (the tool refuses). |

**What to analyse** — recommended:

| Switch | Recommended | Why |
|---|---|---|
| Network analysis | **On** | Spikes and network bursts for every well. |
| Spike sorting (slow — about an hour per well) | **Off** | Off counts spikes on each electrode in minutes. Turn on only if you need individual neurons and have discussed it with the lab — it uses the graphics card for hours. |
| Activity scan | **On** | Whole-chip activity maps and quality checks; takes seconds. |
| Use the fast local disk while working | **On** | Several times faster. Temporary files go on the computer's fast disk and are deleted after each job. |
| Convert to NWB first (for sharing on DANDI) | Off, unless you need NWB files | On: every well is also saved as a standard NWB file in your results folder (`<project>/NWB/…`), and the analysis reads it from there. Needs a one-time `./setup-nwb.sh` in your Orchestration-MEA folder (ask for help the first time). |

If you turn on the fast disk, open **Advanced settings** and set **Fast-disk
folder** to `/home/<your-user>/mea_scratch` (it is created and cleaned up for you).
Leave everything else in Advanced as it is.

**Where analyses run**

Network analyses run on this computer, or on the **lab cluster**: the lab's
three computers share one queue, and each date runs on whichever is free, so
three dates can be analysed at once. To use the cluster, choose **The lab
cluster**, press **Use the lab's three computers** (each one's own paths are
filled in), and press **Check the cluster**. It sends a small test to each
computer and shows what each one can and cannot do. When every computer says
**Ready**, save. The Progress tab then shows *Waiting for a free computer in the
lab cluster* or *on benshalom-labtower2* next to each date. Dates must be on
the NAS. Details for whoever maintains it: `docs/CLUSTER.md`.

Press **Save settings**.

> Settings are locked while analyses are running, so a change cannot disturb
> work in progress. They unlock when the current analyses finish.

---

## Part 4 — Analyse recordings

There are two ways. Most people use the first.

### Choose dates yourself — "Add recordings" tab

Start on the **Dashboard** and choose a pipeline.

- **MEA Orchestration** is the default. It runs the lab’s Network analysis
  and Activity scans according to Settings. New recordings in watched
  projects and the Master Sheet always use this pipeline.
- **Nextflow** sorts spikes in Network recordings with KiloSort
  and can take several hours per well. You’ll see this choice when the
  Pipeline Maintaining Person has enabled it.
- **Axonal tracking** finds how far each neuron's axon reaches and how fast
  signals travel along it. It needs AxonTracking recordings; allow up to an
  hour per well. You’ll see this choice when the Pipeline Maintaining Person
  has enabled it. It only runs on dates you pick.
- **Spike sorting** is a choice inside MEA Orchestration, on the **Add
  recordings** page: **Kilosort** (the lab's usual sorter), **Lupin**, or
  **Both, to compare**. It sorts the Network recordings of the dates you pick
  into neurons; the Activity scan is not run. You’ll see this choice when the
  Pipeline Maintaining Person has enabled it. The first option leaves
  everything as the lab set it in Settings.
- **Use both pipelines** saves two sets of results. A recording with only
  an Activity scan can only use MEA Orchestration.

1. On **Add recordings**, check **Pipeline** before picking dates. You can
   change it here. You see a card for every recording date in a watched
   project; pick another watched project from the list at the top, or **Look
   somewhere else** for any other folder.
   - **analysed** — already done.
   - **partly done** — one of the two analyses is done.
   - **copying** — the recording is still being copied from the rig; wait.
2. Tick the dates you want (or press **Select all new**).
3. Press **Analyse N dates** at the bottom.

The dates are analysed in order, one at a time (you can allow two at once under
**Settings → Advanced → Network analyses at once**, if the lab agrees).

**Already analysed by someone?** A date that anyone has already analysed is
marked **analysed**, with who did it. If you tick it anyway, the bar at the
bottom tells you who analysed it, when, and **the folder where its results
already are** — usually you can just use those. It is skipped unless you also
tick **Run it again anyway**, which computes its results again and replaces
them (the earlier run stays in the history). A date that is **analysing** or
**in queue** shows who started it, and cannot be added a second time. If the
earlier results have been deleted, the date counts as not analysed.

### Automatic — "Watch for new"

Press **Watch for new** (top right). From then on, every new recording date that
appears in any watched project (see Part 3) is analysed automatically, once its
copy has finished. Each date is shown as started by the person who added its
project. Dates from all projects wait in **one line, first come, first served**:
a date waiting for its turn says so on **Progress** (*Next in line*, *2nd in
line*…). Press **Pause watching** to stop picking up new dates in every project
(analyses that are already running carry on); to stop just one project, pause it
in **Settings → Watched projects**.

### Who started what

Every date in **Progress** says who started it and when (*started by Ana · 14
Oct, 09:12*). The Dashboard's **Run history** has a **Started by** column, and
each run's page shows the name and email. **Who did what** on the Dashboard
lists every sign-in, every date queued, held, resumed or stopped, every queue
reset and every settings change, with the person's name — so if something
stopped, you can see who stopped it.

---

## Part 5 — Follow progress

Open **Progress**. If you chose both pipelines, the same date has two lines.
Use **Details** on the **Nextflow** line to find its results folder and reports.
Retrying Nextflow keeps completed wells and runs only the missing ones.
The **Reports** tab shows MEA Orchestration reports.

Axonal tracking has its own tab, **Axonal tracking**: every date it was run on,
each well's progress, and **Results** with the picture of all axons and
the table of neurons. Lengths are minimums, and “No axon seen” does not mean
the neuron has none.

Dates sorted with a sorter you chose have their own tab, **Spike sorting**: how
many neurons each sorter found and how many passed the quality check, well by
well. **Compare** shows one well with both sorters side by side, with the reasons
neurons were turned away and pictures of the spikes. If a page says a well has
**No neurons**, the sorter found nothing in it; that is a result, not a failure.

The four numbers at the top count recording dates: **Waiting**, **Analysing**,
**Done**, **Need attention**. Below them, in this order:

- **On each computer**: one card per computer, with the date it analyses now
  (project, who started it or "Master Sheet", how long it has run, wells
  finished so far), or **Free**. All of them fit on the screen, so you can see
  at a glance that every computer is busy.
- **Running now**: the same dates with their buttons (Wells, Log, Hold).
- **Next in line**: the dates waiting, first in line at the top.
- Then each project, with a line for each pipeline used on a finished or held date.

If a yellow bar says **This page was updated on the server**, press **Reload**:
the page you have open is older than the bench's.

| Label on a date | Meaning |
|---|---|
| **In line** | Waiting for a free slot; it starts automatically. |
| **Waiting for copy** | The recording is still arriving from the rig. |
| **Analysing** | Running now. "N wells finished so far" updates as it goes. |
| **Done** | Both analyses finished. A note says how many wells finished. |
| **Paused — will resume** | Interrupted (e.g. the computer restarted). It continues when you press **Watch for new** — the page asks first, and you can keep it on hold instead. |
| **On hold** | Taken off the queue by hand. Nothing starts it until you press **Resume**. |
| **Needs attention** | Something went wrong — press **Log** to see why, or ask for help. |

**Buttons on each line**

- **Wells** — a map of every chip, one circle per well:
  green = finished · amber = no activity (no spikes found) · red = a problem
  (the reason is written underneath) · dashed = not in the recording file (the
  rig recorded no data for that well — not an error) · faint = not recorded.
  Hover over a circle to read what happened to that well.
- **Log** — what the analysis did, step by step, in a side panel. Errors are
  highlighted in red. **Show everything** shows the raw log.
- **Report** — opens the newest report for that date (appears once a report exists).
- **Details** — the full page for this analysis run (see Part 5b).
- **Hold** — take this date off the queue and keep it for later. If it is
  being analysed, that stops now; wells that already finished keep their
  results, so resuming repeats only the well that was in progress.
- **Resume** — put a date that is on hold back in the queue.
- **↻** — analyse this date again.

**Reset queue** (above the list, shown while anything is unfinished) stops all
analyses that are running, takes everything waiting off the queue, pauses
**Watch for new**, and puts all those dates **On hold**. Finished results are
not touched. Use it when the plan changes — for example to run only the
activity scan: press **Reset queue**, switch off **Network analysis** in
**Settings**, save, then press **Resume** on the dates you want (only the
activity scan runs; the Network part stays on hold).

Typical times with spike sorting off: a few minutes per well, so roughly
30 minutes to 2 hours per recording date depending on its size.

---

## Part 5b — The Dashboard

The **Dashboard** tab answers "is everything all right?" at a glance. It
updates by itself every few seconds; you never need to reload.

- **Analyse recordings** — choose a pipeline and recording dates, or open reports.
- **Status line** — whether the page is watching for new recordings, and how
  many analyses are running out of how many are allowed at once.
- **Needs attention** — only shown when something needs you: a failed date, an
  analysis that has written nothing for a long time (it may be stuck), or a
  problem with the computer (memory almost full, a disk nearly full, the
  graphics card needing a restart). Click a red line to open that run.
- **Running now** — one card per analysis in progress: how many wells are done
  out of how many, a progress bar, and an estimate of the time left. The
  estimate improves as more wells finish; it is only a guide.
- **The computer** — how busy the processors are, how much memory is free, the
  graphics card, and the free space on each disk. **Analysis programs running
  now** lists the programs working on recordings, including other people's.
- **Run history** — every analysis ever run, newest first. Filter by project,
  by analysis, or by outcome. Click a row to open it.

**A run's page** (from the history, a card, or **Details** on Progress):

| Section | What it shows |
|---|---|
| Top | The date, project, outcome, and **Report** / **Log** buttons. "Run 2 for this date" means it was analysed before. |
| Steps | What happened, in order: queued, started, converted to NWB, analysed, finished — with the time of each. |
| Wells | Every well with its outcome, the step it reached, how many spikes were found, how long it took, and why it failed if it did. |
| NWB conversion | Only when NWB conversion was on: one line per well converted. |
| What it produced | Where the results, NWB files, report and log were written, and how big they are. |
| Settings it ran with | The settings used for *this* run, even if Settings has changed since. |

Press **← Back** (or your browser's back button) to return. Runs from before
the dashboard existed show "imported from before history was kept" and have
no step or settings record — that is expected.

---

## Part 5c — The Master Sheet tab

The bench works through the old dates on the lab's master sheet whenever no
one's date is waiting; anyone's date always goes first. Every finished date
has its report right next to it:

- **Recently done** — the newest finished dates, each with a **Report** button.
- **Projects on the sheet** — press **Reports** on a project to see each of its
  finished dates with its **Report** button, and, when there is one, the report
  of several of its dates together (**All in one**).
- **Every date** — every date on the sheet; finished ones have a **Report**
  button next to the date.

A finished date says *no report yet* while its report is still being made.

---

## Part 6 — Get a report from an AI

For a written interpretation, run your own AI assistant in a terminal on
the analysis computer. The bench does not start an AI or write the interpretation
automatically. You can use any assistant that runs there and
can run commands — for example **Claude Code** (`claude`) or **ChatGPT Codex**
(`codex`). The first time, it asks you to sign in with your own account.

**The standard report can be made for you.** In the **Reports** tab, open
**Making reports** and switch on **Make the report automatically when dates
finish**. Every date then gets the lab's standard report as soon as its
analyses end, with whichever analyses were run: Network analysis, Activity
scan, or both. **Make reports for every finished date** does the same on
demand. Each report folder also holds a note for the AI (`PROMPT.md`); the page
shows the one command to run (`cd … && claude "Read PROMPT.md and do what it
says."`) to have it add what your instructions ask for and explain the results.

A date analysed with the **activity scan only** gets a report too: its Network
tab says there are no Network results, which is expected, and the report opens
on the Activity scan tab.

You can also ask the AI directly. The instructions are already waiting in your
results folder: every time you start analysing, the tool places
`AI_REPORT_INSTRUCTIONS.md` and a `report_tools` folder there.

**Steps**

1. Log in to the analysis computer (as in step 1.1) and go to your results folder:

   ```bash
   ssh <your-user>@benshalom-labtower1
   cd <your results folder>
   ```

2. Start your AI assistant, e.g. type `claude` or `codex`, and sign in if asked.

3. Paste a message like this (fill in your folder, project and dates):

   ```
   Instructions: <your results folder>/AI_REPORT_INSTRUCTIONS.md
   Output folder: <your results folder>
   Please make me a report on <project> for <dates, e.g. 25 and 28 August>.
   ```

   You can also ask for "all finished dates", "everything in September", and so on.
   If it asks permission to run a command, allow it.

4. After a minute or two it tells you:
   - where the report is,
   - a short plain-language summary with the main numbers,
   - what to be careful about (unreliable wells, noisy electrodes, silent wells).

**Open the report:** in the control page, **Reports** tab → **Open report**
(or the **Report** button on that date's line in **Progress**).

**What is in a report**

- **One date:** one page with two tabs — **Network analysis** and **Activity
  scan** — with a summary, quality checks, every measurement per well, plots,
  activity maps and the pipeline's raster plots. Every table is also saved as a
  spreadsheet (CSV) next to the report.
- **Several dates:** an **overview** with trends over time and a link to each
  date's full report.

**Asking for more:** you can ask the AI for extras — for example "compare the
80K and 30K groups", "only show burst rate and duration", "make a figure for
my slides". It adds them in a separate `extras` folder and leaves the standard
report unchanged. If your groups are not recorded in the data, it will ask
which chips belong to which group.

**Good to know:** the AI may only *read* your results and *create* report
folders. It never changes your data, and every number it gives you comes from
the report's tables. Without spike sorting, a "unit" is an **electrode
channel**, not a neuron.

**The first-look report (whole project).** Once it is set up, the bench also
builds the lab's first-look report (BenShalomLab/MEA_Bench_Reports) for the whole
project every time a date's report is made: plate and well identity, QC, activity
development, electrode maps, six Network metrics and example rasters, with a
backup site of every plate and run. It takes about 10 minutes and is built one
project at a time on the analysis computer. In the **Reports** tab each project
has a **First look** line with **Open report** and **Rebuild**; if a build fails,
the line says why. The report writes only to its own folder (`REPORTS_ROOT`), never
to the results or the NAS.

The conditions, DIVs and example wells in it are a draft until the analysis
owner confirms the design (`status: owner-confirmed` in
`REPORTS_ROOT/PROJECT.inputs/design.json`); until then the report says
"Reference preview".

To set it up (once per computer), see `docs/BENCH_HOOK.md` in MEA_Bench_Reports,
then in **Reports → Making reports** give the MEA_Bench_Reports folder, its
configuration file and its Python, and switch it on. It is off until then.

---

## Part 7 — Everyday tasks

| I want to… | Do this |
|---|---|
| Use the page again later | Part 2: open the tunnel, go to `http://localhost:<your-port>`. |
| Analyse more dates | **Add recordings** → tick → **Analyse**. |
| Redo one date | **Progress** → **↻** on that line. |
| Stop everything now | **Stop all** (top right). Dates that were running must be analysed again later. |
| Change settings | **Settings** → change → **Save settings** (only while nothing is analysing). |
| See if the tool is running | Log in, then `systemctl --user status mea-ui`. |
| Restart the tool | Log in, then `systemctl --user restart mea-ui`. **This stops any analysis that is running.** |
| Turn the tool off | Log in, then `systemctl --user stop mea-ui` (also stops running analyses). |
| Start it again after turning it off | Log in, `cd` to your Orchestration-MEA folder, run the `systemd-run …` command from step 1.7. |
| Get the newest version of the tool | Ask Hitesh first; then log in and run `git pull` in both folders, then restart the tool. |

---

## Rules for sharing the computer

The analysis computer is shared, and so is the control page: everyone can hold,
stop or reset any analysis, and change the settings. Everything is recorded
under your name. **Before stopping, holding or resetting someone else's
analysis, or changing the settings, ask them** — the settings (where recordings
come from, where results go, which analyses run) apply to everyone's analyses.

Please also:

1. **Never change, move or delete anything in the recordings folders** on the
   NAS. The tool only reads them.
2. **Never stop or delete other people's work.** Only use the buttons in *your*
   control page; do not stop processes you did not start.
3. **Keep spike sorting off** unless you have agreed it with the lab — it ties
   up the graphics card for hours.
4. **Mind the disk space.** Results go to your own folder on the large analysis
   disk. Temporary files on the fast disk are deleted automatically after each job.
5. **Use your own port number** so you do not open someone else's page.

---

## Troubleshooting

| What you see | What to do |
|---|---|
| `ssh: Could not resolve hostname` | Use the full address of the analysis computer (ask the administrator); connect to the university network/VPN first. |
| The page does not open (`localhost refused to connect`) | Is the tunnel window still open? Did you use your own port in both places? Is the tool running (`systemctl --user status mea-ui`)? |
| `Address already in use` when opening the tunnel | Another tunnel is already open on that port — close the other terminal window, or restart your computer's terminal. |
| *Can't reach the analysis server* on the page | The tool is restarting or stopped. Wait a minute and reload; otherwise restart it (Part 7). |
| A date says **Needs attention** | Press **Log** and look for red lines; ask for help with a screenshot. |
| **Wells** says *Reading well results…* for a long time | The results disk is busy with running analyses; it can take a minute or two. You can keep using the page. |
| **Needs attention** says an analysis has written nothing for a long time | Open it and press **Log**. If the last lines are old, it may be stuck; it is stopped automatically after the time limit and can be run again with **↻**. |
| The Dashboard says the graphics card needs a restart | Detection-only analysis (the default) still works. Ask the administrator to restart the computer when nothing is running. |
| A date stays **In line** for hours | Dates run one (or two) at a time; the others wait their turn. |
| The AI says `report_tools/make_report: not found` | Start analysing once from the page (it writes the report tools into your results folder), then ask again. |
| The AI says a date is *not finished yet* | Wait until **Progress** shows it as **Done**, then ask again. |
| `git clone` asks for a password and rejects it | Use a GitHub *personal access token* as the password, and check you have been given access. |

When asking for help, include: your user name, your port, the date folder, and
a screenshot of the page.

---

## Words used in this guide

| Word | Meaning |
|---|---|
| **Analysis computer** | The lab's shared Linux computer, *benshalom-labtower1*, where the analyses run. |
| **Terminal** | A window where you type commands. |
| **SSH / tunnel** | A secure way to log in to, or connect to a page on, the analysis computer. |
| **Port** | A number that identifies your copy of the control page (e.g. 8012). |
| **Recording date folder** | A folder named like `260821` (21 Aug 2026) containing one session's recordings. |
| **Chip / well** | A MaxTwo plate (e.g. `M07037`) and one of its wells. |
| **Network analysis** | Finds spikes on each electrode and network bursts (moments when many electrodes fire together). |
| **Activity scan** | A quick scan of the whole chip showing where the activity is. |
| **Spike sorting** | Separating spikes into individual neurons. Slow; off by default. |
| **Unit / channel** | Without spike sorting, one electrode channel (not a neuron). |
| **Silent well** | A well where no spikes were detected. |
| **Not in the recording file** | The rig did not record data for that well; nothing to analyse — not an error. |
