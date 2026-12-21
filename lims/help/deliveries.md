# Deliveries

This guide follows sequencing data from upload to permanent storage. It shows how to confirm a delivery on the Task Queue page, how to handle top-ups and reads that belong to no library, and what to do when a delivery never completes.

## How sequencing data arrives

A **delivery** is one folder of files that the sequencing facility (the vendor) uploads for us, with an ID such as dlv-000001. It holds reads files (FASTQ, BAM, CRAM or signal files), a **checksum file** that lists a fingerprint of each file's contents, and other files such as reports and sample sheets.

A background program, called **the worker**, reads each uploaded file and compares its fingerprint with the checksum file. A file that does not match raises a task; a new upload of it is checked again. When every listed file has arrived and matched, the worker suggests which library each group of reads belongs to. These suggestions are **proposals**. The delivery then waits for a person to confirm it. Nothing is copied into permanent storage before that.

A delivery is in one of these states:

| State | What it means for you |
| --- | --- |
| Receiving | Files are arriving or being checked. Listed under **Arriving** on the [Task Queue](/help/queue). Nothing to do. |
| Incomplete | A file in the checksum file has not arrived 24 hours after the last upload. Listed under **Waiting on the vendor**, with a task "a delivery is missing files". |
| Awaiting confirmation | Every file arrived and matched. A **Confirm delivery** card appears at the top of the Task Queue, and a Slack notice links to it. This is where you come in. |
| Confirmed | A person confirmed it. This is final. |

A delivery with no checksum file 6 hours after its last upload opens a task, "a delivery has no manifest".

## Recording a sequencing submission first

A **library** is the prepared material that is sequenced. Before tubes go to the facility, the libraries can be recorded as a **submission**: the tube handed over, the library type and the facility. The LIMS issues each library an **output ID** such as SQ00012, which goes on the facility's sample sheet and is never reused. It also records the hand-off of the tube, and asks for a reason when the tube does not suit the library type.

There is no page for recording a submission in the LIMS yet. Until there is, you record the library while confirming the delivery, as described below.

Why it helps: the facility puts the output ID in the file names or sample sheet it sends back, so the worker matches those files to the right library exactly. Your proposals arrive filled in and you mostly check them. Without a submission, the worker guesses the tube and type, and you fill in more yourself.

## Confirming a delivery

You confirm a whole delivery at once: which library each group of reads belongs to. You need the **user** or **admin** role. Viewers see the cards with the choices greyed out and no confirm button.

<!-- screenshot: the delivery card with two proposals -->

### The delivery card

Each card is headed **Confirm delivery dlv-000001**. Under the heading are the vendor, the folder, how long ago every file matched its checksum, and how many reads files it holds. Other files (checksum files, reports) need nothing from you.

The table has one row per **read set**: the files that belong together, such as the R1 and R2 files of one run. The columns show the file names (**Read set**), their **Size**, the **Participant** (such as P101) and **Belongs to**, where the worker's proposal is already chosen.

### Choosing where each read set belongs

Check each row against the sample sheet. To change a row, open its **Belongs to** list. The choices are grouped by participant:

- **A proposed library**, shown as output ID, type and tube, for example "SQ00012 · ad-wes-tumor · tube 000065 (proposed)". "(proposed, no submission recorded)" means the worker suggested a new library for data that came without a submission.
- **A submitted library**, marked "(submitted, waiting for data)".
- **A top-up**, such as "Top-up of SQ00012". See [Top-ups](#top-ups).
- Under **Other**, **New library (no submission recorded)…** for data that matches nothing in the list.
- Under **Other**, **Not a library's reads (ignore)**.

When you pick a new library, two fields appear in the row:

1. **Tube**: the LIMS number of the tube that was sequenced, for example 000065.
2. **Type**: the library type.

If the worker proposed the new library, these start with its guess. Rows you change from the proposal are marked. Rows that name the same library become one library.

### When the LIMS asks for a reason

Each row has a **Reason…** link. Leave it empty unless the LIMS asks for one. It asks when something does not fit, for example:

- the tube is from a normal specimen but the type is a tumor type (or the other way round), or the tube was not made from the material the type sequences;
- the files are a kind the type's sequencing platform does not produce, or come from differently named read sets;
- files the worker matched exactly to another library are now in this one.

Fix the row if it is wrong. If it is right, open **Reason…**, write why, and confirm again. Your reason is recorded.

You cannot change the tube or type of a submitted library; choose a different library instead.

### Top-ups

A **top-up** is more data for a library that already has data, for example when it is sequenced again to reach the needed depth. The worker proposes one when the file names carry the output ID of a library whose data already arrived. You can also choose one from the **Belongs to** list. A top-up gets a new output ID for the same library and type, and QC judges depth and coverage on the library's data together. See [Runs and results](/help/runs).

### Reads that belong to no library

Every reads file must belong to a library or be marked **Not a library's reads (ignore)**. Use ignore for reads that are not ours, such as the facility's control samples. Ignored reads are not copied into permanent storage; they wait in the upload area until someone discards them. See [Files left out of a delivery](#files-left-out-of-a-delivery).

### Confirming

1. Check every row.
2. Click **Confirm delivery dlv-000001**.
3. A dialog sums up what will be recorded: each library with its number of files, how many files are ignored, and which rows you changed from the worker's proposal. Click **OK** to confirm, or **Cancel** to go back.
4. If anything is missing or the LIMS needs a reason, the problems are listed under the card and nothing is recorded. Fix them and click again.

The confirmation is recorded in the audit log under your name. If the worker changed its proposals after you opened the page, the LIMS refuses the confirmation; reload the page and check each row again.

### What happens next

- Each library is confirmed. A library without a submission gets its output ID now.
- The worker copies each reads file into the data bucket, our permanent storage, under the delivery's folder. The name follows IGI Sample Nomenclature v2.3: the library's sample ID, the type's tag and the output ID, then the rest of the vendor's file name. Reports and sample sheets keep their own names.
- Once each copy is checked, the worker removes the file from the upload area.
- QC starts by itself once a library's files are copied. See [Runs and results](/help/runs).
- If a participant now has two libraries of the same type, a task opens so you can decide whether to withdraw one. See [Task Queue](/help/queue).

The confirmed libraries are listed on the participant's page. See [Samples and tubes](/help/samples).

### If a confirmation was wrong

You cannot undo a confirmation on a LIMS page. If files were confirmed to the wrong library, raise it with an admin. An admin can't reopen a delivery once any of its discarded files have been deleted.

## Closing a delivery that never completes

Sometimes the facility stops uploading before every file in its checksum file arrives. The delivery then sits under **Waiting on the vendor**. Leave it unless the vendor says they have finished. Then close it as **unverified**:

1. On the delivery's row, open **Close unverified…**. The "a delivery is missing files" task has the same action, **Close the delivery unverified…**.
2. Write a reason, for example "vendor confirmed the run has no more files".
3. Click **Close**.

A reason is required because closing skips the vendor's checksums: nothing vouches that the files arrived intact. The LIMS records your reason and flags the delivery unverified. The worker computes each file's fingerprint itself, and the delivery then appears as a **Confirm delivery** card that you confirm as usual. Until the worker's next pass, within a few minutes, the delivery stays under **Waiting on the vendor**.

The page offers this only for an incomplete delivery. For a delivery with no checksum file at all, ask an admin.

## Files left out of a delivery

After you confirm a delivery with ignored reads, the worker opens a task, "files were left out of a delivery" (its **Kind** on the Task Queue reads "files not kept"). The files stay in the upload area until someone discards them. Nothing deletes them on a timer until they are discarded.

To discard them:

1. Find the task on the [Task Queue](/help/queue) or open its task page.
2. Open **Discard the 2 files left in incoming…** (the number matches the files). Each file is listed with its size, ticked.
3. Untick any file you want to keep for now.
4. Write a reason, for example "vendor's control library, not ours". A reason is required.
5. Click **Discard**, then confirm the dialog.

Discarded files wait 7 days before the worker deletes them from the upload area. Nothing in the data bucket changes. Your reason is recorded, and when no left-out file remains the task closes by itself.

### Changing your mind

Until they are deleted, discarded files are listed on the Task Queue under **Scheduled for deletion**, with who discarded them, the reason and when they will go. To undo a discard, click **Keep** on that file's row. The file is a left-out read again, and the worker opens a new "files were left out of a delivery" task for it.

**Keep** works until an hour before the deletion time; after that the row says "too late to keep". If a delivery is reopened while its discarded files are still waiting, they are kept too.

## Who can do what

| Action | Viewer | User | Admin |
| --- | --- | --- | --- |
| See deliveries and tasks | Yes | Yes | Yes |
| Confirm a delivery | No | Yes | Yes |
| Close a delivery unverified | No | Yes | Yes |
| Discard left-out files | No | Yes | Yes |
| Undo a confirmation | No | No | Outside the LIMS pages |
