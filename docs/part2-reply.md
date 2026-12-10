**Re: MIG-2318: what happens if the welcome email call fails**

Hi all,

Good questions. To be upfront: the import service I built doesn't call the notification service yet, so these answers are about how it would behave once that call is added, and what I'd change before it goes live.

**If the call fails, what does our tool get back?**

The same as if nothing went wrong. The batch response is the usual 207, and that client's result is `created` (201) with its new id. The email is sent separately from the import, only after the whole batch is saved, so a failure there won't change your results. If we reported the record as failed, your tool would retry a client that is actually fine.

**Will the notification be lost?**

With a simple "save the client, then call the service" setup, yes, it can be. If the call fails, or our server restarts at the wrong moment, nothing remembers that the email still has to go out. Rerunning the batch won't fix it either: the client already exists by then, so we don't create it again and the call never happens.

That's why I'd change it before notifications go live. When we save a client, we also save a "send welcome email" task together with it: both are saved or neither is. A background job sends these tasks and keeps retrying while the email service is down. If one keeps failing, it gets flagged and we resend it ourselves, because a rerun won't bring it back. Very rarely an email could go out twice, so each task gets its own id and we'll ask the email team to skip repeats. We still need to check they can.

**What happens when we rerun the batch?**

Clients we already have come back as `existed` (200) with the same id as before, so you won't get duplicates. If what you send differs from what we have, the result is `failed` with code `conflict` (409), and we leave the saved client alone. We only make the welcome email call for clients created for the first time, for example ones that failed in the earlier run. A rerun never triggers a second call for a client we already have.

One more thing to agree with the clinics: the owners we migrate are already their customers, so I don't think they should get a welcome email at all. If the clinics agree, we keep it switched off for migrated clients, and everything above only matters if they do want it.

Thanks,
Hung
