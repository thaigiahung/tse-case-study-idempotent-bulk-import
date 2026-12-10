**Re: MIG-2318: what happens if the welcome email call fails**

Hi all,

Good questions. To be upfront: the import service I built doesn't call the notification service at all yet. What follows is how I'd add it, and where the risks are.

**If the call fails, what does our tool get back?**

The same as if nothing went wrong: that client comes back as "created" (201) with its new id. The call would only happen after the whole batch is saved, and a failure there won't change your results. If we reported the record as failed, your tool would retry a client that is actually fine.

**Will the notification be lost?**

With a simple "save the client, then call the service" setup, yes, it can be. If the call fails, or our server restarts at the wrong moment, nothing remembers that the email still has to go out. Rerunning the batch won't fix it either: the client already exists by then, so we don't create it again and the call never happens.

So I'd do it differently. When we save a client, we also save a short "send welcome email" note in the same step, so we never have one without the other. A background job sends these notes and tries again when the email service is down. If one keeps failing, it gets flagged and our team resends it. A rerun won't bring it back, for the same reason as above. Very rarely an email could go out twice, so each note has its own id and we'll ask the email team to ignore repeats of it. We still need to confirm they can.

**What happens when we rerun the batch?**

Clients we already have come back as "already existed" (200) with the same id as before, so you won't get duplicates. If what you send differs from what we have, you get "conflict" (409) and we leave the saved client alone. Only clients that are created for the first time get a welcome email, for example ones that failed in the earlier run. A rerun doesn't email anyone a second time.

One thing worth checking with the clinics: these are existing customers, so do they need a welcome email at all? I'd suggest keeping notifications off during the migration.

Thanks,
Hung
