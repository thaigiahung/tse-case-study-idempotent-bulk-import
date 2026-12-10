**Re: MIG-2318 – what happens when the "welcome email" call fails**

Hi Data Migration team,

Short version: your results stay the same, nothing is lost, and a rerun is safe. In more detail:

**1. If that call fails, what does our tool get back?**
The normal result for that record: "created" (code 201) with the new client's id. The client really is saved, so a problem with the email service never turns a record into a failure. The notification is a follow-up job and is not part of the import result.

**2. Will the notification be lost?**
No. In the same save as the client, we also write a "send welcome email" task. Think of it as a to-do list saved together with the client: either both are saved or neither is. A background job works through the list and, if the email service is down, tries again with longer and longer waits. After repeated failures the task is flagged for a person to look at. Even a server crash does not lose it, because the task is stored with the client. One honest caveat: in rare cases an email could be sent twice, for example if the server stops right after sending. To cover this, the email service ignores repeats of the same task.

**3. What happens when we rerun the batch?**
Clients that already exist come back as "already existed" (code 200) with the same id. If the data differs from what we stored, you get "conflict" (409) and we leave the saved client untouched. Only newly created clients create a notification task, so a rerun never sends a second welcome email.

**One question for you:** migrated clients are existing customers, so should they get a "welcome" email at all? I suggest we switch notifications off during migration, and agree that with the clinics.

For transparency: this notification part is described here, not built, in the prototype.

Best,
Hung, Technical Support
