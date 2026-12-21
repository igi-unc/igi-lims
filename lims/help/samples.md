# Samples and tubes

The LIMS tracks every tube made from a participant's specimens, from arrival to sequencing. Each tube records the tube it was made from, so any tube can be traced back to the specimen as received. This guide covers registering, deriving, finding, labelling and correcting tubes.

## Core ideas

- **Participant.** A person enrolled in a study. The LIMS issues the IGI patient ID (P001, P002, ...) and never reuses a number. Each participant also has a 3-digit UNC number, shown as a UNC ID such as UNC316.
- **Collection.** The specimen as it arrived (pleural fluid, blood, tissue), with its received date. A collection is not a tube and gets no label.
- **Tube.** Anything in a labelled tube: supernatant, cells, a pellet, DNA, RNA, a library. Tubes made straight from a collection are *first-generation* tubes with no parent.
- **Derivation chain.** Every later tube records its parent tube, so there is a chain from the collection to each tube.
- **LIMS number.** A six-digit number (000000 to 999999) that the LIMS gives each tube when it is registered. It is printed under the 2D code on the label.
- **Sample ID.** The full name of the tube under the IGI Sample Nomenclature. The LIMS builds it for you; you never type one in.

### Reading a sample ID

Take `IGI-MP-P101-UNC316-26SEP29-PF-PFM-CPU-01-AB-26SEP29`. Its parts, in order:

| Part | Example | Meaning | Comes from |
|---|---|---|---|
| Project | IGI | always IGI | fixed |
| Cohort | MP | the study cohort | participant |
| Patient ID | P101 | IGI patient ID | participant |
| UNC ID | UNC316 | UNC number | participant |
| Received date | 26SEP29 | 29 Sep 2026 (year, month, day) | collection |
| Specimen | PF | pleural fluid | collection |
| Fraction | PFM | pleural fluid mononuclear cells | this tube |
| Material | CPU | cryopreserved viable cells | this tube |
| Aliquot | 01 | the tube's number among its siblings | issued by the LIMS |
| Operator | AB | initials of the person who made the tube | this tube |
| Processing date | 26SEP29 | the date the tube was made | this tube |

The first six parts are shared by every tube from one collection. Aliquot numbers run from 01 to 99 and are never reused, even after a tube is deleted.

## Adding a participant

1. Open **Register** in the menu and click **Register a participant**.
2. The **IGI patient ID** is filled in for you. (Admins can type an existing number instead.)
3. Enter the **UNC number** (3 digits; UNC316 is entered as 316) and choose the **Cohort**.
4. Add **Notes** if needed and click **Save**.

A UNC number can belong to only one participant. Once a participant has tubes, the cohort and UNC number can no longer change, because they are part of every sample ID.

The participant page also holds **Clinical details** and **HLA alleles**, which workflow runs use. See [Runs and results](/help/runs).

## Registering a collection and its first tubes

1. Open **Register** and, on the **2. Collection** card, click **Register a collection** (or use **Register a collection** on the participant page).
2. Choose the **Participant**, **Received date** and **Specimen**. These three go into every tube ID from this collection.
3. Fill in the rest: **Site**, **Biobank source**, **Received from**, **Received by**, **Time collected**, **Time received**, **Container**, **Transport temperature**, **Appearance**, **Quantity received**, **Unit** and **Notes**. The two time fields take a time on the received date; click **other date** if it was a different day.
4. Click **Register collection, then add tubes**.
5. On the next page, add one group of identical tubes at a time (for example 4 × PFS-FRZ, then 10 × PFM-CPU). Choose the **Fraction** and **Material**, then the **Number of tubes** and the processing and storage fields (see below).
6. Click **Create**, or **Create and add another group** to stay on the page. Click **Done** when finished.

<!-- screenshot: the Add tubes form with fraction, material and the metadata block -->

### The tube fields

Every field is required: **Number of tubes**, **Processed on (date/time)**, **Operator**, **SOP / protocol**, **Biobank source**, **Quantity (per tube)**, **Unit**, **Status**, **Freezer**, **Rack**, **Box**, **Position (first tube)** and **Notes**. Choose **NA** (or 0 for a quantity) where one does not apply. Apart from Notes, each is a list; if an option is missing, ask an admin to add it under **Codes**. Every tube made in one go gets the same freezer, rack, box and position: edit each tube afterwards to give it its own position.

Below these is a **Metadata** block. Its fields depend on the fraction and material you chose (for example kit, concentration, cell count or RIN). Fields marked * are required. **Scan kit / reagent** reads a kit or reagent box with the camera, a USB scanner or typed text, and fills in the kit and its lot. An expired box is flagged.

If the storage slot you chose already holds an Available or In use tube, the form warns you and names that tube. Choose another slot, or click **Create anyway (slot is shared)**.

After you create tubes, the first new tube's page opens.

## Deriving child tubes

A derived tube is made from another tube: an enriched fraction, a pellet, a culture, DNA, RNA, cDNA, a peptide eluate or a library.

**From the tube you are holding:** open the parent tube's page and click **Derive new tube(s) from this**.

**From the Register page:**

1. On the **Register** page's **3. Derived specimen** card, click **Register a derived specimen**.
2. **Step 1:** choose the **Participant**, the **Fraction of the new tube** and the **Material of the new tube**, then click **Find eligible parent tubes**.
3. **Step 2:** the page lists the collections and tubes the rules allow as the source. Pick one and click **Continue with this parent**. Tubes that are not allowed are listed under **tube(s) not eligible**, with the reason.
4. You can also scan or paste the parent's ID under **Or scan the parent tube directly** and click **Continue**.

The derive form has the same fields as above. Tick **All parent material used – mark parent as Depleted** if you used up the parent.

### When the rules say no

The derivation rules decide which fractions and materials can be made from what. A processing date earlier than the received date or the parent's is also flagged. If a rule blocks you, nothing is saved and the page lists the reasons under **Blocked by derivation rules**. If this is a real exception, write a **Justification for override** and click **Create anyway (override)**. The tube is then tagged **rule override**, and your justification is kept in the history.

## Finding things

- **Search box.** The box at the top of every page takes a full sample ID (a USB or Bluetooth barcode scanner types into it), a LIMS number (with or without leading zeros), a patient ID such as P101, or a UNC ID such as UNC316. Anything else lists the tubes whose ID contains your text.
- **Samples.** Two tabs. **By participant (tree)** shows a participant's collections and every tube made from them as a tree. Hover over a box for details, click a tube to pin it and see its label, and use +/− to fold branches. **All samples (table)** lists tubes with filters for **ID contains**, **Participant**, **Cohort**, **Specimen**, **Fraction**, **Material** and **Status**, and an **include deleted** box.
- **Scan.** Opens your device's camera. Hold a tube label's 2D code inside the frame and the tube's page opens. Tick **stay on this page and list scanned tubes** to scan several tubes in a row. You can also type or paste an ID and click **Open**. Allow the browser to use the camera when it asks.

<!-- screenshot: the participant tree with one tube pinned -->

## The tube page

Each tube has one page. It shows the ID, LIMS number, status (Available, In use, Depleted, Shipped or Destroyed) and any tags (**edited**, **corrected**, **rule override**). Below that come **Provenance** (the chain from the collection to this tube, and its children), **Tube** (its fields and storage **Location**), **Metadata**, the **Label** preview with its print history, **Chain of custody**, **Attachments**, **Data files**, **Sequencing QC** and **Record history** (every change, who made it and why).

### Editing a tube

Click **Edit** to change the SOP, biobank source, quantity, unit, status, storage location, notes or metadata, or to move the tube to another parent from the same collection. The **Reason for the change** is optional but kept in the history. Changes take effect at once and are flagged in the history and the audit log.

### Correcting a value printed on the label

The received date, operator and processing date are printed on the label, so they cannot be edited. If one is wrong:

1. On the tube page open **Correct a value printed on the label**.
2. Choose the **Field** and enter the correct value.
3. Enter a **Reason** (required) and click **Record correction**.

The right value is shown beside the original, and the tube is tagged **corrected**. The ID and label stay as printed. A received date belongs to the collection, so correct it on the collection page (**Correct the received date**). That correction applies to every tube from the collection.

### Deleting a tube

Open **Delete this record** on the tube page. Deletion keeps the record and its aliquot number. A tube that still has children cannot be deleted. A deleted tube can be restored the same way. A collection can be deleted only while it has no tubes.

### Custody, attachments and data files

- **Record a hand-off** adds a custody event: **Date/time**, **From** and **To** (a person or a place), **Purpose**, **Condition on receipt**, **Recorded by** and **Notes**. Use **Also set status to** to mark the tube In use, Shipped or Available in the same step. Custody events cannot be edited or removed.
- **Attach a file (trace, image, report)** stores any file with the tube.
- **Link a data file** records where a sequencing file is stored. Choose the **Assay** and **Platform**. The form then suggests a file name that starts with the sample ID.

## Labels

Each tube's label is printed once.

1. Right after you create tubes, click **Send N label(s) to the printer**. You can also click **Send this label to the printer** on a tube page. On a collection page, tick tubes (or **select all** / **select Available only**) and click **Send selected labels to the printer**.
2. The job joins the **Print queue** (top menu). The print station next to the label printer prints jobs oldest first, one label per tube in aliquot order.
3. Collect your labels at the printer.

On the **Print queue** you can **cancel** a queued job and **requeue** one that failed or was cancelled. For a job stuck while printing, check whether its labels came out before using **stuck? requeue**: it prints them again and needs a reason.

**Reprints.** A tube with a printed label cannot be queued again from a collection page. To replace a lost, smudged or misprinted label, open **Reprint this label** on the tube page, give a **Reason** and click **Reprint**. The reason is kept and appears in the audit log's changes-only view.

## Sample QC imports

Instrument readings can be loaded from an export file instead of typed in.

1. Open **QC** in the menu (**Sample QC** tab) and click **Import instrument results**.
2. Choose the **Export file** and the **Instrument**, or leave it on **detect automatically**. Supported: Qubit 4, NanoDrop One, TapeStation (XML) and Countess 3. Click **Upload and read**.
3. Each row of the file is shown with a **Tube ID**. If you named the sample on the instrument with the full tube ID, it is filled in for you. Otherwise scan or type it. Leave it blank to skip the row.
4. Untick any value you do not want, then click **Write values to tubes**.

The values go into the tube's metadata with a link to the stored file. The **Sample QC** tab lists them across tubes.

## Sending tubes for sequencing

Sequencing data is tied to the tube handed to the facility, usually a DNA, RNA or library tube. A sequencing submission creates a library record for each tube. There is no page in the LIMS for recording a submission yet. When data arrives without a recorded submission, you can record the library while confirming the delivery. See [Deliveries](/help/deliveries). Libraries that need attention appear in the [Task Queue](/help/queue).

## The Audit page

**Audit** (top menu) lists every change in the LIMS: who, when, the values before and after, and the reason. Filter by **Table**, **Record ID contains** or **User**. Tick **changes only** to hide routine creations and logins and see only edits, deletions, restores and rule overrides. Every account can open this page.

## Roles

- **viewer:** can read everything but cannot change anything.
- **user:** can register, derive, edit, correct, record custody, import QC and send labels to the printer.
- **admin:** everything a user can do, plus the **Codes**, **Rules**, **Fields** and **Users** pages.
- **printer:** for the computer next to the label printer. It sees only the print station page. Its initials never appear as an operator.
