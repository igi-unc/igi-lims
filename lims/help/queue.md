# Task Queue

The Task Queue lists everything in the IGI system that is waiting on a person: deliveries to confirm, libraries blocked by QC, and open tasks. Each item links to the page where it is fixed, or has a button beside it that fixes it.

## Opening the Queue

Choose **Task Queue** in the menu. The number in its badge is the count of deliveries waiting to be confirmed, blocked libraries, and open tasks that are not snoozed.

<!-- screenshot: the menu with the Task Queue badge, and the top of the Queue page -->

The page shows these sections, top to bottom. A section only appears when it has something in it.

1. **Confirm delivery dlv-000001**: one card for each delivery whose files have all arrived and passed their checksums. See [Deliveries](/help/deliveries).
2. **Blocked libraries**: libraries that failed QC or the identity check.
3. **Open tasks**: everything else, with snoozed tasks folded away at the bottom.
4. **Waiting on the vendor**: uploads that stopped before every listed file arrived. See [Deliveries](/help/deliveries).
5. **Scheduled for deletion**: discarded files waiting out their 7 days, each with a **Keep** button. See [Deliveries](/help/deliveries#changing-your-mind).
6. **Arriving**: deliveries still being checked. Nothing to do here.

## Who can do what

- **Viewers** see the whole Queue and every task page, but no buttons.
- **Users** and **admins** can do everything on the Queue: confirm deliveries, re-run QC, admit or withdraw libraries, and assign, snooze, ping, note and close tasks.
- Pausing automation and changing the concurrent-run limit are admin-only. They are not on the Queue page; they are on the Analysis page. See [Runs and results](/help/runs).

Every action is recorded in the audit log under your name. Most need a reason.

## Blocked libraries

A library is blocked when its QC result or its identity (same-person) check failed. No new workflow run uses it. The **Why** column names the failing check, for example "identity check FAIL". You have three choices.

**Re-run QC.** Use this when something has changed since QC ran, for example the thresholds were updated.

1. Type a reason in the box beside **Re-run QC**, or pick one of the suggested reasons.
2. Click **Re-run QC**. The worker starts the QC workflow again within a few minutes.

**Admit it anyway (bypass).** Use this when you have looked at the result and the library is fine to use.

1. Under **Admit it anyway**, choose the failing check from the list (**QC result** or **identity check**).
2. Type why this library is fine to use.
3. Click **Admit**.

The recorded QC result is not changed; the bypass and your reason are recorded alongside it. If a library failed both checks, admit it once for each. It becomes eligible for workflows when every failing check has been admitted.

**Withdraw it.** Use this when the library should never be used.

1. Under **Or withdraw it**, type why it should not be used.
2. Click **Withdraw**.

A withdrawn library is left out of every future run. Runs that already used it are flagged. Its files stay in the data bucket. If runs used the library, the LIMS also opens a "library withdrawn" task so someone looks at those runs.

## Tasks

A task is one thing a person needs to do, such as look at a failed run. Most are opened by the worker (the program that watches deliveries and runs); a few by the LIMS itself. There is at most one open task per problem. Tasks do not close by themselves: close one when you have dealt with it. (**Retry (same workflow run)** closes its task for you.) If you close a task while the problem is still there, the worker may open a new one.

### What the task row shows

- **Task**: the task ID, for example tsk-000001. Click it to open the task page. If the task has notes, the count is shown below.
- **Kind**: what sort of task it is. See the table below.
- **About**: the delivery, file, library, participant or workflow run it concerns. For a run, also its workflow, participant, attempt, state and last message. **Go to:** links lead to the pages where it is fixed.
- **Owner**: the person who has taken it, or "nobody yet". Below are the assignees, the people the task is meant for. Depending on the kind, they are the admins, all users and admins, or the people subscribed to delivery or run notices.
- **Open for**: how long it has been open.
- **Actions**: the fix for this kind of task (if any), **Close**, and **Assign, snooze, ping…**.

### Assigning a task

1. Click **Assign, snooze, ping…** under the task.
2. Choose a person from the list and click **Assign**. Choose **nobody** to un-assign it.

To take it yourself, click **Take it**. Only active users and admins can own a task. When you assign a task to someone else, the LIMS records a Slack message that mentions them. Taking it yourself does not.

### Snoozing and waking

Snooze a task while you wait for someone, such as the vendor. A snoozed task leaves the main list and the badge count.

1. Click **Assign, snooze, ping…**.
2. Choose how long: **4 hours**, **1 day**, **3 days** or **1 week**.
3. Optionally type what you are waiting for. This is saved as a note.
4. Click **Snooze**.

The task comes back by itself at the end of the snooze. Snoozed tasks are listed under "N snoozed tasks" at the bottom of **Open tasks**, with the time each comes back (**Back at**, in UTC). To bring one back early, click **Wake now**.

### Pinging on Slack

Click **Ping on Slack** to ask for attention now. The message mentions the owner, or the assignees if nobody owns the task. You can ping a task at most once an hour.

### Closing a task

1. Type what was done in the **what was done (optional)** box beside **Close**.
2. Click **Close**.

What you typed is saved as a note and in the task's history.

## The task page

Click a task ID to open its page; Slack links lead here too. It has:

- **State**: open (and for how long), snoozed until a time, or closed (when and by whom).
- **About**, **Owner** and the **Assigned roles**, and when and by whom the task was **Opened**.
- **Act on it**: the same actions as on the Queue. Shown to users and admins while the task is open.
- **Notes**: what people found or did. Type in the box and click **Add note**. Notes stay in the LIMS and are never sent to Slack.
- **Slack messages**: each message recorded for this task, how many people it mentions, and whether it was posted. Until Slack is set up for this LIMS, messages stay "waiting to be posted". A person with no Slack ID on file cannot be mentioned.
- **History**: every change (opened, assigned, snoozed, woken, pinged, reminded, closed), who made it, and the reason.

<!-- screenshot: a task page showing Act on it, Notes and History -->

## Slack messages

Slack messages name the task and its kind only, never sample IDs or file names, and link to the task page.

Until the LIMS is connected to Slack, messages wait on the task page as "waiting to be posted"; nothing is lost.

## Task kinds

| Kind | What it means | What to do |
|---|---|---|
| delivery incomplete (`delivery_incomplete`) | A file listed in the vendor's manifest is still missing 24 hours after the last upload. | Ask the vendor. If they confirm there are no more files, use **Close the delivery unverified…**, give a reason and click **Close**. See [Deliveries](/help/deliveries). |
| delivery no manifest (`delivery_no_manifest`) | A delivery has no checksum manifest 6 hours after the last upload. | Ask the vendor for the manifest. The Queue has no close button for this kind. |
| file mismatch (`file_mismatch`) | A file's checksum does not match the vendor's manifest. | Ask the vendor to upload the file again. Close the task once it has passed. |
| file unlisted (`file_unlisted`) | A file arrived that is not in any manifest. | Check with the vendor whether it belongs to the delivery. |
| promotion failed (`promotion_failed`) | A verified file could not be copied into the data bucket after confirmation (it changed, disappeared, or the copy did not match). | Tell an admin. |
| checksum failed (`checksum_failed`) | The job that reads a large file's checksum failed. | Tell an admin. |
| files not kept (`files_not_kept`) | Reads marked as belonging to no library at confirmation are still in the incoming bucket. | Use **Discard the N files left in incoming…**, with a reason. They are deleted 7 days later; until then **Keep** under **Scheduled for deletion** undoes it. See [Deliveries](/help/deliveries). |
| identity failed (`identity_failed`) | QC found that a library does not match the participant's other libraries (same-person check FAIL). The library is blocked. Assigned to admins. | Check the tube and delivery for a mix-up. Then re-run QC, admit, or withdraw the library under **Blocked libraries**. |
| library blocked (`library_blocked`) | A library that runs already used became blocked. Those runs are flagged. | Open the library from **Go to:** and decide under **Blocked libraries**. Review the flagged runs. See [Runs and results](/help/runs). |
| library withdrawn (`library_withdrawn`) | A library that runs already used was withdrawn. Those runs are flagged. | Review the flagged runs; decide whether to run the workflow again without it. |
| duplicate library type (`duplicate_library_type`) | A participant now has two different libraries of the same type (top-ups do not count). Raised when a delivery is confirmed. | Use **Withdraw one of the N libraries…** to withdraw the one that should not be used, or put them in different analysis groups on the participant page. See [Samples and tubes](/help/samples). |
| run failed (`run_failed`) | A workflow run failed. | Read the message under **About** and the run page. To try again, click **Retry (same workflow run)**: this starts the next attempt and closes the task. See [Runs and results](/help/runs). |
| run stale (`run_stale`) | A running workflow has not reported progress for 30 minutes. | Check the run page. If it is stuck, use **Cancel the workflow run…**, give a reason and click **Cancel workflow run**. |
| hla alleles needed (`hla_alleles_needed`) | A workflow that starts by itself is waiting for the participant's HLA alleles. | Use **Record HLA alleles** under **Go to:**. Or, for a workflow that can type HLA itself, use **Let the workflow type HLA itself…**, choose the workflow, give a reason and click **Start without alleles**. |
