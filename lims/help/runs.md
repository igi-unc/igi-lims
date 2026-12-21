# Runs and results

After sequencing data is confirmed, the LIMS runs workflows on it: first QC, then the analysis workflows. This guide explains when runs start by themselves, how to start, retry and cancel them, and where to read the results.

## The workflows

| Workflow | What it is for | What it needs | Starts by itself? |
| --- | --- | --- | --- |
| **qc** | Checks every new library's data: read quality, depth, and that the data comes from the right person. | Any confirmed library. | Yes, after a delivery is confirmed. |
| **lens** | Neoantigen prediction from DNA and RNA. | One tumour DNA library (exome or genome), one normal DNA library (exome or genome) and one tumour RNA library. HLA alleles, or your permission to type them from the reads. | Yes, once the requirements are met. |
| **immunonx** | Neoantigen prediction: somatic variants, fusions and neoantigen candidates. | One tumour exome, one normal exome and one tumour RNA library. HLA alleles, or your permission to type them. | No: a person starts it. |
| **rna_quant** | Aligns tumour RNA and counts transcripts. | One tumour RNA library. | No: a person starts it. |

LENS takes one library of each type the group has, so extra types (for example a single-cell library) go along with the three it requires. ImmunoNX and rna_quant take only the types they require.

### Analysis groups

Analysis workflows run once per **analysis group**. A group is a set of one participant's libraries that are analysed together. By default, each collection with tumour libraries gets its own group, named T0, T1 and so on in the order the collections were received, and every normal library joins every group. The LIMS keeps these default groups up to date as data arrives.

On the participant's page, under **Analysis groups**, you can rename a group, choose its libraries, add a group, or remove one (its runs are kept). Once you choose a group's libraries yourself, the LIMS stops updating that group.

## How runs start

**QC** starts by itself. When you confirm a delivery (see [Deliveries](/help/deliveries)), the participant's confirmed libraries are queued for one QC run once their files are copied. If a QC run is already active for that participant, newly confirmed libraries wait for the next one.

**LENS** starts by itself for a group when all of the following are true:

1. The group's eligible libraries meet the requirements in the table above, with only one library of each type.
2. The participant's HLA alleles are recorded, or a person has let LENS type HLA itself (see [HLA alleles](#hla-alleles)).
3. Nothing is in flight for the participant: no library is waiting to be confirmed, waiting for QC or in QC, and no run of LENS for that group is queued or running.
4. 20 minutes have passed since the participant's set of eligible libraries last changed. This quiet period lets related data arrive together.
5. The group has not already run LENS on exactly these libraries. A failed run is never restarted automatically; a person retries it.

A queued run then waits for a free slot:

- At most 5 runs run at once. Others stay **queued** until a slot opens.
- An admin can pause automation (there is no button for this on the pages yet). While it is paused, the Analysis page shows a yellow banner and no automatic run starts. Runs already going carry on, and a run you start by hand still launches.

If two libraries of the same type are eligible in one group, the group is not ready. The reason shows on the Analysis page; choose the group's libraries on the participant's page to settle it.

## The QC page

The **QC** menu has two tabs. **Sample QC** shows instrument results on tubes. **Sequencing QC** shows the QC workflow's results: verdicts per check, charts of each metric, and a **Libraries** table, worst first. Use the filters to narrow it.

<!-- screenshot: Sequencing QC tab with the Checks chart and the Libraries table -->

Each library gets a verdict:

- **PASS**: every check passed.
- **WARN**: at least one check is borderline. A WARN does **not** clear the gate.
- **FAIL**: at least one check failed.
- **NA**: the check could not be assessed.

### Identity checks

QC also checks that the data belongs to the right person:

- **Same person.** QC compares each library's genotype with the participant's other libraries, including earlier ones that already passed QC. A library passes if it matches. It counts as **NA**, which is allowed, when it is the participant's only library, or when its type cannot be checked this way (T-cell receptor libraries).
- **Recorded sex.** For DNA libraries, QC compares the sex the reads show with the sex recorded on the participant's page. A disagreement fails the library's QC, because it may mean a swapped sample or a wrong record. Nothing is compared if no sex is recorded.

### Eligible and blocked

A library becomes **eligible** for analysis when its QC verdict is PASS and its same-person check is PASS or NA. Otherwise it is **blocked**: it leaves the line until a person decides. A blocked library also flags any analysis run that already used it, and a task appears in the [Task Queue](/help/queue).

A top-up counts together with the library's earlier data: if the combined depth or coverage meets the threshold, the data passes. The participant's page shows this as "→ pass with its library's other data".

You can deal with a blocked library in two places:

- In the [Task Queue](/help/queue): **Re-run QC**, **Admit** it anyway (a bypass with your reason; the recorded result is kept), or withdraw it.
- On the participant's page, under **Sequencing data**: tick libraries and choose **Re-run QC on the ticked rows**. Blocked libraries and libraries waiting for QC are ticked for you. Pick a reason. The ticked libraries go through QC again from scratch; the others keep their results. You cannot re-run QC while a QC run for that participant is queued or running.

## The Analysis page

The **Analysis** page refreshes every minute. It shows:

- **Tiles**: runs running and queued, tasks **waiting on a person** (click to open the Task Queue), and runs that succeeded or failed in the last 7 days.
- **Libraries by stage**: Submitted → Data in → Confirmed → In QC → Eligible → Running workflows → Summarizing results → Reports available, with **Blocked** to the side. Click a stage to list its libraries.
- **Ready to start, or nearly**: workflows a group could run but has not, with what each is waiting for (for example "waiting for HLA alleles"). **Start…** or **Open…** takes you to the participant's page.
- **Workflow runs in progress**, **By participant** (each participant's latest run per workflow) and **Finished in the last 7 days**.

<!-- screenshot: Analysis page tiles and Libraries by stage -->

### Run states

| State | Meaning |
| --- | --- |
| **queued** | Waiting to start (a free slot, the next check, or the end of a pause). |
| **running** | Running. Progress shows tasks done of the total, and how many were reused from an earlier attempt. |
| **succeeded** | Finished. Results are summarized a few minutes later. |
| **failed** | Stopped with an error. A task is opened in the Task Queue. |
| **cancelled** | Stopped at a person's request. |

Tags you may see: **cancel requested**, **flagged** (an input library was withdrawn or blocked after the run started), **manual** or **retry** (how it was started), and **attempt 2** and so on for retries.

### The run page

Click a run ID, such as wrk-000001, to open its page. It shows the run's libraries, state, times, who created it, any bypasses it depends on, links to its logs and files, and all its attempts. While it runs, **Live output** shows the workflow's console and tasks, updated about every 20 seconds. **Manifest** lists the rows the run gave the workflow, one per library. Links to logs and files open in a new tab and need your own read access to the results storage.

### Starting a run by hand

1. Open the participant's page and go to **Start a workflow**. Each row is a group and a workflow.
2. If the workflow has run for this group before, or some required library type is missing, pick a reason from the list. Choose **Another reason…** to type a new one; it joins the list for the next person. A first, complete run needs no reason.
3. Click **Start** *workflow*, or **Run** *workflow* **again**. Confirm the libraries in the dialog.

The run is queued and starts within a few minutes. To change which libraries go in, change the group first. If the files are still being copied, the LIMS asks you to try again in a minute or two.

Starting without a required library type records a bypass with your reason, and the run carries it.

### Retrying, cancelling and re-running

On a **failed** or **cancelled** run, the **Actions** row offers:

- **Retry (same workflow run)**: the next attempt of the same run. It resumes, reusing the tasks that already finished.
- **Retry (from scratch)**: the next attempt runs every task again.

A retry gets a new run ID and the page opens it. Only the latest attempt can be retried, and not if an input library has since been withdrawn or blocked.

On a **queued** or **running** run, open **Cancel the workflow run…**, add a reason if you like, and click **Cancel workflow run**. The run stops within a few minutes. A later retry resumes from the tasks already done.

To **re-run** a workflow that succeeded, for example after new data or a workflow update, use **Run** *workflow* **again** on the participant's page with a reason. A re-run is a new run, not an attempt of the old one. QC is re-run with **Re-run QC on the ticked rows** (see above).

## HLA alleles

LENS and ImmunoNX use the participant's HLA alleles. Record them on the participant's page under **HLA alleles**: class I (two each of HLA-A, HLA-B and HLA-C) and, optionally, class II, with their source. Runs started from then on carry them.

If no alleles are recorded, LENS waits before it starts by itself, and a task asks for the alleles. Both workflows can type HLA from the reads instead. To allow that, on the participant's page under **Start a workflow**, open **Let** *workflow* **type HLA itself…**, pick a reason, and click **Start without recorded alleles**. This records a bypass and closes the HLA task. The workflow row then reads "types HLA itself (no recorded alleles)".

An ImmunoNX run's results compare the alleles given to the run with the alleles the workflow typed. The **HLA class I** headline reads "matches the typing" or "differs from the typing".

## The Results page

**Results** lists summarized runs, newest first, each with its headline values. Filter by **Participant** and **Workflow**. A run is summarized a few minutes after it succeeds, if its workflow has a summary; at present those are QC and ImmunoNX.

Click a run to open its summary. **Run details** goes back to the run page, and **all result files** opens its files. A **partial** tag means part of the summary is missing; **no summary** means it could not be made. Coloured hints (ok, warn, fail) help you read the values; they never block anything.

- **QC** summary: each library's verdict, the checks that did not pass, the same-person comparisons, informational findings, and links to the QC report.
- **ImmunoNX** summary: HLA, same person, sequencing QC, somatic variants, fusions, neoantigen candidates by tier, and links to the full tables and reports.

<!-- screenshot: an ImmunoNX results page with the headline values and the pVACview buttons -->

### pVACview

On the results page of a succeeded ImmunoNX run, **Class I** and **Class II** open pVACview, the neoantigen candidate viewer, inside the LIMS with that run's candidates already loaded on **Visualize and Explore**. Your LIMS login is all you need. The run page has the same links. The first open after a quiet spell can take about 30 seconds while pVACview starts.

Marks and comments you make in pVACview are not saved in the LIMS; export them from pVACview to keep them.

## Who can do what

| | Viewer | User | Admin |
| --- | --- | --- | --- |
| See QC, Analysis, Results, run pages and pVACview | Yes | Yes | Yes |
| Start, retry, cancel and re-run runs; re-run QC | No | Yes | Yes |
| Change analysis groups; record HLA alleles; let a workflow type HLA | No | Yes | Yes |
| Admit a blocked library | No | Yes | Yes |
| Pause automation; change the concurrent-run limit | No | No | Yes |

Launching, retrying, cancelling and re-running are always done by a person in the browser, and every bypass records who did it and why.
