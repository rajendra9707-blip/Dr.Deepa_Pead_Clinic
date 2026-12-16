# Babies and Children's Clinic

Offline-first pediatric clinic desktop application built with Python, PySide6 and SQLite.

## Clinic installation

The clinic runs `D:\DeepaClinic\DeepaClinic.exe` (Desktop shortcut **Dr Deepa
Clinic**). That folder holds only the app, its data (`clinic.db`) and the local
`Backups` folder. To update the app, close it and replace `DeepaClinic.exe` with
the new build from `dist\`; never replace `clinic.db`.

`run_app.bat` runs the source code against the same data by setting
`CLINIC_DATA_DIR=D:\DeepaClinic`. Use only one of the two at a time.

## Run

For Windows, double-click `run_app.bat`. It creates a project-local Python
environment and installs the required packages the first time it runs. An
internet connection is needed for that initial package installation.

To install and start manually:

```powershell
python -m pip install -r requirements.txt
python main.py
```

## Build Windows executable

```powershell
python -m pip install pyinstaller
pyinstaller --noconfirm clinic.spec
```

The first run creates an empty `clinic.db` next to the exe: no patients, bills or
medicines, with the vaccination schedule and clinic contact details preloaded.
Running from source with `run_app.bat` uses `D:\DeepaClinic` when it exists,
otherwise a `data` folder next to the script. Login with:

- Admin: `admin` / `admin123`
- Reception: `reception` / `reception123`

Change these passwords immediately after installation.

The login username is selectable from the active user list. “Remember this
device securely” is enabled by default and stores the sign-in encrypted with
Windows DPAPI, tied to the current Windows user account. Use it only on a
private, password-protected Windows account. Successful manual sign-in
automatically opens the clinic on later launches; **Lock / Sign Out** clears
the saved sign-in. Uncheck the option to require a password on every launch.

Selecting **Print Case Paper** opens a print preview first; choose the printer
and press Print there to send it.

When sharing a finalized bill by WhatsApp, the app opens a prefilled draft and
selects the receipt PDF in the file manager. Drag the PDF into the WhatsApp
chat, review the attachment, and send it manually; the app does not attach or
send it automatically.

In **Patient Records**, select a patient and choose **Edit Selected Patient**
to update their details, registration date, active status, or communication
consents. The patient ID is read-only and cannot be changed.

Registration warns when the child's name or mobile matches an existing patient.
Review the matching records and cancel if the child is already registered.
For a sibling sharing the parent's number, choose **Register as new child**.

In **Communications**, doctor/admin accounts can choose **Doctor Message / Article**,
write a personal message, paste Instagram/YouTube/article URLs (one per line),
and choose a PDF. Open the WhatsApp draft, drag the PDF selected in File Explorer
into the chat, and send it manually. The app does not upload the PDF automatically.
Changing the patient or message type clears the chosen links and PDF to avoid
sharing the previous patient's material.

After sending, select the message in Communications history and choose
**I sent it — mark selected as sent**. This stores **Sent**, the confirmation
time, and the staff username; it is staff confirmation, not a delivery receipt.
Birthday and vaccine queues also have **I sent this - mark as sent** buttons.
Use **Retry unsent draft** for a failed or unconfirmed message. Confirmed sent
messages cannot be retried through this button. **View selected message** shows
the exact recorded text and PDF path. Marking a reminder sent does not mark a
vaccine as administered.

The Dashboard refreshes whenever you open it. Today's birthday patients appear
below the summary cards: select a patient and click **Prepare birthday wish**.
Review the message, choose **Open draft in WhatsApp**, then press **Send** in
WhatsApp. Changing the patient or message type replaces the draft with a fresh
personalized template.

For vaccine reminders, use **Vaccination reminders** on the Dashboard. Select
one or more due vaccines and choose **Send reminders to selected**, then review
and send each draft in WhatsApp. If a patient is missing, create/check their vaccination chart in
**Vaccination Management → Patient Chart**. Reminder eligibility still requires
an eligible due dose, a valid mobile number, and guardian consent.

Administrators can use **Settings → Patient field requirements** to choose
**Required** or **Not required** for each patient detail field, then save the
dialog. These choices apply to registration and editing; required fields show
an asterisk. Mobile number is always required and must contain exactly 10 digits
(an optional +91 prefix is accepted). Alternate mobile is optional unless
configured as required, but must also be valid when entered. Full name is
required by default. Uncheck **Date of birth is
known** to register without a DOB. Required manual age applies only when DOB
is unknown. Communication consent remains an individual choice.

Consultation billing defaults to the follow-up fee when the selected visit is
within the configured follow-up window (5 days by default) of the patient's
previous paid consultation; otherwise it defaults to the new consultation fee.
Configure the window and both fees in **Settings**. Staff can still change the
consultation type before finalizing.

Use the **Pharmacy Bill History** tab to search finalized pharmacy bills and
print or share an older receipt (double-click a bill to preview it). Finalized
bills remain in history after closing and reopening the application. After
finalizing a consultation or pharmacy bill, choose **Print / Preview**, **Send
via WhatsApp**, or **Close**. The print preview lets the staff inspect the
receipt before choosing a printer.

A consultation bill does not need a visit created in advance. The Visit list
defaults to **New visit today**, which is created when the bill is finalized.
If the patient already has an unbilled visit from today, that visit is used
instead, and older visits can still be chosen from the list. After a new
patient is registered, the app offers to open their consultation bill straight
away.

Registration and patient editing show two consent ticks: **WhatsApp updates**
(receipts, vaccination reminders, birthday and festival wishes, announcements)
and **Promotions & Instagram links**. **Customize each message type** shows the
individual choices.

## Vaccination management

The clinic-selected schedule is loaded from the supplied image labeled **IAP
Recommended Immunization Schedule 2020–21**. Its age windows are preserved in
the app; handwritten dates and batch stickers were not imported. Because the
source is dated, the clinic doctor should verify it before relying on it for
clinical decisions. Administrators and doctors can maintain the schedule.
An administrator can create a doctor account in **Settings → Add Staff Account**.

In **Vaccination Management**, generate a patient chart from the configured
ages and the patient's DOB, or create a fresh chart with no proposed dates.
Generation is idempotent and keeps existing/completed records. Doctors can
modify patient-specific dates, mark entries **Not Applicable** (history is
preserved), record administrations, and print patient or blank charts through
print preview. In a patient chart, tick **Given** to record a dose. For a dose
reported as given elsewhere, its date can be left unknown; it is labeled for
verification and is not treated as a verified completion or sent as an overdue
reminder. DOB-based dates are schedule calculations only. Doses scheduled
before a patient's hospital registration date display as **Past**, not
**Overdue**, and are excluded from reminders. A dose can become overdue only
after its due date/window passes on or after the hospital registration date;
overdue dates are not catch-up recommendations.

Reception staff can use **Due & Reminders** to find overdue, due-today, and
next-30-day entries. WhatsApp actions require recorded vaccination-reminder
consent. Select several due rows or **Select All Visible** to queue one
personalized message per patient; selected vaccine doses for the same patient
are combined. Edit the shared message template and use placeholders such as
`{Patient Name}`, `{Guardian Name}`, and `{Vaccine Details}`. The app opens
each family's WhatsApp draft separately for staff to review and send manually;
it does not send automatically or expose recipients to one another.
**Copy Number for Call** prepares the guardian's number; the app does not place
calls or claim a message was delivered.

In **Communications → Bulk Message**, choose **Start bulk message** to compose Birthday Wishes,
Festival Greetings, or Children's Day Wishes before selecting recipients. For
festivals, enter the occasion name (for example, Diwali) and edit the message
template. Birthday recipients are listed by their next birthday date, defaulting
to today through the next 29 days; staff can change the date range. Only active
patients with matching consent and valid mobile numbers are included.
Children's Day uses Festival Greetings consent. The queue opens a separate
personalized draft for each family; staff must review and send manually.
WhatsApp Desktop is launched directly when available, with WhatsApp Web as a
fallback. All outgoing messages, including receipts and vaccination reminders,
include “Follow us on Instagram for baby care videos and child health updates.”
and the URL configured in **Settings → Instagram URL**. This clinic footer is
included once, including in custom messages. If the URL is blank, it is omitted.
The existing consent checks for each message category still apply.


## Branding and printed documents

Consultation bills, pharmacy bills, case papers and vaccination charts share
the clinic's poster look: the logo (`assets/clinic_logo.png`) on a lavender
header, a purple title pill, lavender detail panels, a magenta total and a pink
footer with the clinic phone and address. The footer reads **Settings →
Mobile number** and **Address**, and the line under the logo shows the doctor
name, qualifications and registration number from Settings. Bills overflow to
extra pages automatically for long medicine lists. If the logo file is missing,
the clinic name is printed as text instead.

## Navigation

The sidebar has seven items. Related pages open as tabs:

- **Patients**: Patient Records and Register New Patient (F3 / F2)
- **Billing & Pharmacy**: Consultation Bill, Pharmacy Bill (with its bill
  history) and Medicine Inventory (F5 / F6 / F7)
- **Settings** (administrators): Clinic Settings and Backup and Restore. Other
  staff see this item as **Backup and Restore**.

F4 opens Communications and F8 opens Vaccination Management.

## Bulk WhatsApp messages

In **Communications**, choose **Bulk message: all or selected patients**. Pick
**Clinic Announcement**, Festival Greetings, Birthday Wishes or Children's Day
Wishes and write the message. The next screen selects every active registered
patient who can receive it, meaning guardian consent for that message type is on
and the mobile number is valid. It also shows how many were left out. Deselect
anyone you want to exclude, then continue to the queue.

The queue opens one personalized WhatsApp draft per family. Press **Send** in
WhatsApp, then **I sent it - open next patient**, which records the message as
sent and opens the next family's draft. **Skip patient** moves on without
opening a draft. WhatsApp does not allow this app to send automatically, so
every message is still sent by a person pressing Send.

### Free broadcast lists (optional)

On the recipient screen, **Export selected as contacts (free broadcast list)**
saves the selected parents as a `.vcf` contacts file, at most 256 per file (the
WhatsApp limit for one broadcast list). Import it into the clinic phone's
contacts, create a **New broadcast** in the WhatsApp Business app, add those
contacts and send the message once. Only parents who have saved the clinic's
number receive broadcast messages, so use the queue for anyone else. The
clinic uses only free WhatsApp features; no paid WhatsApp API is used.

## Backups

The app backs up the database automatically once a day when it opens, and keeps
the newest 30 copies (`ClinicBackup_YYYYMMDD_HHMMSS.db`). Copies are made with
SQLite's online backup and checked before they are kept, so a backup taken
while a bill is being saved is still complete.

By default the backups go to `My Drive\DeepaClinic Backups` when Google Drive
for desktop is installed (for example `G:\My Drive`), which uploads them to
Google Drive automatically. Without Google Drive they go to a `Backups` folder
next to the app. If the chosen folder is unavailable, the backup is saved in
that local folder instead and a warning is shown.

**Settings → Backup and Restore** shows the folder and the last backup, and has
**Backup Now**, **Change Backup Folder**, **Open Backup Folder** and **Restore
Backup** (administrators). Restoring saves a `pre_restore` safety copy of the
current data first, then closes the app so it can be reopened on the restored
data.

Patient data (`clinic.db`) and backups are excluded from the git repository.
